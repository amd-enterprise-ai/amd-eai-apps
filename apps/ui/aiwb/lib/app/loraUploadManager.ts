// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

/**
 * Background upload engine for onboarded LoRA folders: streams each file to
 * object storage as a multipart upload (a small file is just one part) and
 * shares one cleanup routine between an explicit cancel and a terminal failure.
 */

import { APIRequestError } from '@amdenterpriseai/utils/app';

import type { OnboardLoraSubmission } from '@/components/features/loras/OnboardLoraModal';
import type { LoraFolderFile } from '@/lib/app/loraFolder';

import {
  completeMultipartUpload,
  createAdapterArtifact,
  deleteAdapterArtifact,
  getAdapterArtifact,
  signMultipartParts,
  startMultipartUpload,
  waitForAdapterArtifactRemoval,
} from './artifacts';

// How many parts of one file may be in flight at once.
const MAX_CONCURRENT_PARTS = 3;

// How many part numbers to request signed URLs for in one batch, requested shortly before they
// are uploaded so their 15-minute signature does not expire before a slow transfer reaches them.
const SIGN_BATCH_SIZE = MAX_CONCURRENT_PARTS;

const RETRY_ATTEMPTS = 3;
const RETRY_BASE_DELAY_MS = 500;

export class LoraUploadCancelledError extends Error {
  constructor() {
    super('Upload was cancelled');
    this.name = 'LoraUploadCancelledError';
  }
}

type TransferFailureReason = 'network' | 'status' | 'invalidResponse';

/**
 * A part transfer that failed. `reason` and `statusCode` are what retry decisions are made on,
 * so they are carried as data rather than recovered by matching the message text.
 */
export class LoraUploadTransferError extends Error {
  constructor(
    message: string,
    public readonly reason: TransferFailureReason,
    public readonly statusCode?: number,
  ) {
    super(message);
    this.name = 'LoraUploadTransferError';
  }
}

/**
 * How an upload ended. Every ending is a value rather than a thrown error class, so the caller
 * decides what to tell the user from `status` and never has to infer it from what was thrown.
 */
export type LoraUploadOutcome =
  | { status: 'completed' }
  | { status: 'cancelled' }
  | { status: 'failed'; error: unknown }
  /**
   * Every file was uploaded but the artifact did not report Ready within the polling window. It is
   * deliberately left in place, because it will usually settle on its own and deleting a finished
   * upload over a slow readiness check would throw all the transferred bytes away.
   */
  | { status: 'notReady' }
  /**
   * The upload was cancelled or failed, and deleting the artifact failed as well, so it may still
   * exist. `after` says which of the two it followed, since the user only asked for one of them.
   */
  | {
      status: 'cleanupFailed';
      after: 'cancel' | 'failure';
      uploadError: unknown;
      cleanupError: unknown;
    };

export type LoraUploadProgress = {
  bytesUploaded: number;
  bytesTotal: number;
};

export type PutPartFn = (
  url: string,
  blob: Blob,
  signal: AbortSignal,
  onProgress: (loadedBytes: number) => void,
) => Promise<{ etag: string | null }>;

/** Real PUT over the network. Tests inject a stub instead of exercising this. */
const xhrPutPart: PutPartFn = (url, blob, signal, onProgress) =>
  new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new LoraUploadCancelledError());
      return;
    }
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    signal.addEventListener('abort', onAbort);
    const cleanup = () => signal.removeEventListener('abort', onAbort);
    xhr.open('PUT', url);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded);
    };
    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve({ etag: xhr.getResponseHeader('ETag') });
      } else {
        reject(
          new LoraUploadTransferError(
            `Upload failed with status ${xhr.status}`,
            'status',
            xhr.status,
          ),
        );
      }
    };
    xhr.onerror = () => {
      cleanup();
      reject(
        new LoraUploadTransferError('Network error during upload', 'network'),
      );
    };
    xhr.onabort = () => {
      cleanup();
      reject(new LoraUploadCancelledError());
    };
    xhr.send(blob);
  });

function throwIfAborted(signal: AbortSignal): void {
  if (signal.aborted) throw new LoraUploadCancelledError();
}

/** Resolves after `ms`, or rejects as soon as the signal aborts so a cancel is not held up by a backoff. */
function delay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new LoraUploadCancelledError());
      return;
    }
    function onAbort(): void {
      clearTimeout(timer);
      reject(new LoraUploadCancelledError());
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

/** A parent signal plus a handle to abort everything that shares the derived signal. */
function linkAbort(parent: AbortSignal): {
  signal: AbortSignal;
  abort: () => void;
  dispose: () => void;
} {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (parent.aborted) {
    abort();
  } else {
    parent.addEventListener('abort', abort, { once: true });
  }
  return {
    signal: controller.signal,
    abort,
    dispose: () => parent.removeEventListener('abort', abort),
  };
}

/**
 * Runs `fn` up to RETRY_ATTEMPTS times with exponential backoff. `fn` learns which attempt it is
 * and what the previous one threw, because a retry has to be able to tell "never happened" from
 * "may already have happened".
 */
async function withRetry<T>(
  signal: AbortSignal,
  fn: (attempt: number, previousError: unknown) => Promise<T>,
  shouldRetry: (error: unknown) => boolean,
): Promise<T> {
  let previousError: unknown;
  for (let attempt = 1; ; attempt += 1) {
    throwIfAborted(signal);
    try {
      return await fn(attempt, previousError);
    } catch (error) {
      // An aborted fetch surfaces as an AbortError rather than our own cancel error.
      throwIfAborted(signal);
      if (
        error instanceof LoraUploadCancelledError ||
        attempt >= RETRY_ATTEMPTS ||
        !shouldRetry(error)
      ) {
        throw error;
      }
      previousError = error;
      await delay(RETRY_BASE_DELAY_MS * 2 ** (attempt - 1), signal);
    }
  }
}

function failureStatus(error: unknown): number | undefined {
  return error instanceof LoraUploadTransferError ||
    error instanceof APIRequestError
    ? error.statusCode
    : undefined;
}

// `fetch` rejects with a TypeError when the request never reached the server, which is how a
// dropped connection surfaces from the API calls (the part PUTs report it as a typed reason).
function isNetworkFailure(error: unknown): boolean {
  return (
    (error instanceof LoraUploadTransferError && error.reason === 'network') ||
    error instanceof TypeError
  );
}

/**
 * Transient failures worth another attempt: a dropped connection, a timeout, throttling, a
 * server-side error, or a 403 (an expired signature, re-signed on the retry). Any other 4xx means
 * the request itself is wrong and repeating it cannot help.
 */
function isRetryableTransferError(error: unknown): boolean {
  if (isNetworkFailure(error)) return true;
  const status = failureStatus(error);
  if (status === undefined) return false;
  return status === 403 || status === 408 || status === 429 || status >= 500;
}

// Whether the server may have processed the request even though the client saw a failure:
// a dropped response or a timeout/5xx says nothing about whether the work was done.
function isOutcomeUnknown(error: unknown): boolean {
  const status = failureStatus(error);
  return (
    isNetworkFailure(error) ||
    status === 408 ||
    (status !== undefined && status >= 500)
  );
}

const isNotFound = (error: unknown): boolean =>
  error instanceof APIRequestError && error.statusCode === 404;

type UploadFileParams = {
  project: string;
  artifactName: string;
  entry: LoraFolderFile;
  signal: AbortSignal;
  onBytesUploaded: (totalBytesForThisFile: number) => void;
  putPart: PutPartFn;
};

async function uploadFile(params: UploadFileParams): Promise<void> {
  const { project, artifactName, entry, putPart } = params;
  // The part workers share one signal so the first failure stops its siblings instead of
  // letting them keep sending gigabytes for a file that can no longer complete.
  const linked = linkAbort(params.signal);
  const { signal } = linked;
  try {
    // The signal is deliberately not passed to start and complete. Aborting the fetch does not
    // stop the server, so a cancel's DELETE could list open uploads before a still-running start
    // creates one, leaving it under a prefix nothing owns. Letting these short calls settle and
    // checking the signal afterwards makes the DELETE come after them. Retrying start is safe for
    // the same reason: delete aborts any upload an earlier attempt left open.
    const { uploadId, partSizeBytes } = await withRetry(
      signal,
      () =>
        startMultipartUpload(project, artifactName, {
          path: entry.relativePath,
        }),
      isRetryableTransferError,
    );
    throwIfAborted(signal);
    if (!Number.isInteger(partSizeBytes) || partSizeBytes < 1) {
      throw new LoraUploadTransferError(
        `Object storage returned an unusable part size for ${entry.relativePath}`,
        'invalidResponse',
      );
    }
    // An empty file still needs one (empty) part for the upload to complete.
    const partCount = Math.max(1, Math.ceil(entry.file.size / partSizeBytes));
    const pendingNumbers = Array.from(
      { length: partCount },
      (_, index) => index + 1,
    );
    const completedParts: { number: number; etag: string }[] = [];
    const bytesPerPart = new Map<number, number>();
    const reportPartProgress = (partNumber: number, loaded: number) => {
      // A retried part restarts from zero; keeping the high-water mark stops the bar moving backwards.
      bytesPerPart.set(
        partNumber,
        Math.max(bytesPerPart.get(partNumber) ?? 0, loaded),
      );
      params.onBytesUploaded(
        Array.from(bytesPerPart.values()).reduce(
          (sum, value) => sum + value,
          0,
        ),
      );
    };
    let cursor = 0;
    const signedUrls = new Map<number, string>();
    const signNextBatch = async (numbers: number[]): Promise<void> => {
      if (numbers.length === 0) return;
      const response = await withRetry(
        signal,
        () =>
          signMultipartParts(
            project,
            artifactName,
            { path: entry.relativePath, uploadId, partNumbers: numbers },
            { signal },
          ),
        isRetryableTransferError,
      );
      for (const part of response.parts) {
        signedUrls.set(part.partNumber, part.url);
      }
    };
    const uploadOnePart = async (partNumber: number): Promise<void> => {
      const start = (partNumber - 1) * partSizeBytes;
      const blob = entry.file.slice(start, start + partSizeBytes);
      const result = await withRetry(
        signal,
        async (attempt) => {
          // The first attempt reuses whatever the pool's lookahead already batch-signed. A 403
          // almost always means a signature expired, so every attempt after the first re-signs
          // fresh rather than reusing the one that just failed.
          let url = attempt === 1 ? signedUrls.get(partNumber) : undefined;
          if (!url) {
            signedUrls.delete(partNumber);
            await signNextBatch([partNumber]);
            url = signedUrls.get(partNumber);
          }
          if (!url) {
            throw new LoraUploadTransferError(
              `No signed URL for part ${partNumber} of ${entry.relativePath}`,
              'invalidResponse',
            );
          }
          return putPart(url, blob, signal, (loaded) =>
            reportPartProgress(partNumber, loaded),
          );
        },
        isRetryableTransferError,
      );
      if (!result.etag) {
        throw new LoraUploadTransferError(
          `Object storage returned no ETag for part ${partNumber} of ${entry.relativePath}`,
          'invalidResponse',
        );
      }
      completedParts.push({ number: partNumber, etag: result.etag });
      reportPartProgress(partNumber, blob.size);
    };
    const failures: unknown[] = [];
    // A small pool of in-flight parts, refilled from `pendingNumbers` as each finishes. A worker
    // never rejects: it records its failure and aborts the siblings, and the pool is awaited in
    // full so no part is still transferring when the caller goes on to delete the artifact.
    const workers = Array.from(
      { length: Math.min(MAX_CONCURRENT_PARTS, partCount) },
      async () => {
        try {
          for (;;) {
            throwIfAborted(signal);
            const next = pendingNumbers[cursor];
            cursor += 1;
            if (next === undefined) return;
            if (!signedUrls.has(next)) {
              const lookahead = pendingNumbers.slice(
                cursor - 1,
                cursor - 1 + SIGN_BATCH_SIZE,
              );
              await signNextBatch(lookahead.filter((n) => !signedUrls.has(n)));
            }
            await uploadOnePart(next);
          }
        } catch (error) {
          failures.push(error);
          linked.abort();
        }
      },
    );
    await Promise.all(workers);
    if (failures.length > 0) throw failures[0];
    // The API orders the parts itself before asking storage to assemble them.
    await withRetry(
      signal,
      async (attempt, previousError) => {
        try {
          await completeMultipartUpload(project, artifactName, {
            path: entry.relativePath,
            uploadId,
            parts: completedParts,
          });
        } catch (error) {
          // Completing consumes the upload id, so a 404 on a retry after an attempt whose outcome
          // was unknown most likely means that attempt already finished the upload. On the first
          // attempt it can only mean the upload is genuinely gone, which must stay a failure.
          // Readiness polling afterwards confirms the file really landed.
          if (
            attempt > 1 &&
            isOutcomeUnknown(previousError) &&
            isNotFound(error)
          ) {
            return;
          }
          throw error;
        }
      },
      isRetryableTransferError,
    );
  } finally {
    linked.dispose();
  }
}

async function runUpload(params: {
  project: string;
  artifactName: string;
  files: LoraFolderFile[];
  bytesTotal: number;
  signal: AbortSignal;
  onProgress?: (progress: LoraUploadProgress) => void;
  putPart: PutPartFn;
}): Promise<void> {
  const {
    project,
    artifactName,
    files,
    bytesTotal,
    signal,
    onProgress,
    putPart,
  } = params;
  const bytesPerFile = new Map<string, number>();
  const reportProgress = () => {
    const bytesUploaded = Array.from(bytesPerFile.values()).reduce(
      (sum, value) => sum + value,
      0,
    );
    onProgress?.({ bytesUploaded, bytesTotal });
  };
  reportProgress();
  // Smallest first: the cheap requests exercise the whole path (create, sign, PUT, complete)
  // and surface a rejection early, before minutes are spent on the multi-gigabyte weights.
  const orderedFiles = [...files].sort((a, b) => a.file.size - b.file.size);
  for (const entry of orderedFiles) {
    throwIfAborted(signal);
    await uploadFile({
      project,
      artifactName,
      entry,
      signal,
      putPart,
      onBytesUploaded: (bytes) => {
        bytesPerFile.set(entry.relativePath, bytes);
        reportProgress();
      },
    });
    bytesPerFile.set(entry.relativePath, entry.file.size);
    reportProgress();
  }
}

const READY_POLL_INTERVAL_MS = 2000;
const READY_POLL_ATTEMPTS = 30;

// A 404 means the artifact is gone and an auth failure will not clear by waiting; anything else
// (a 5xx, a dropped connection) is a blip on a status check and says nothing about the upload.
const isPermanentPollError = (error: unknown): boolean =>
  error instanceof APIRequestError &&
  (error.statusCode === 404 ||
    error.statusCode === 401 ||
    error.statusCode === 403);

async function isArtifactReady(
  project: string,
  artifactName: string,
  signal: AbortSignal,
): Promise<boolean> {
  try {
    const artifact = await getAdapterArtifact(project, artifactName, {
      signal,
    });
    return artifact.storage.readiness === 'Ready';
  } catch (error) {
    throwIfAborted(signal);
    if (isPermanentPollError(error)) throw error;
    return false;
  }
}

/** Whether the artifact reported Ready before the polling window ran out. */
async function pollUntilReady(
  project: string,
  artifactName: string,
  signal: AbortSignal,
): Promise<boolean> {
  for (let attempt = 1; attempt <= READY_POLL_ATTEMPTS; attempt += 1) {
    throwIfAborted(signal);
    if (await isArtifactReady(project, artifactName, signal)) return true;
    if (attempt < READY_POLL_ATTEMPTS) {
      await delay(READY_POLL_INTERVAL_MS, signal);
    }
  }
  return false;
}

/**
 * Deletes the artifact, which also aborts any multipart upload still open under its prefix, so
 * an explicit cancel and a terminal failure both leave object storage clean.
 */
export async function cleanUpLoraUpload(
  project: string,
  artifactName: string,
): Promise<void> {
  try {
    await deleteAdapterArtifact(project, artifactName);
    await waitForAdapterArtifactRemoval(project, artifactName);
  } catch (error) {
    // A 404 means it never existed or is already gone — either way there's nothing left to
    // delete, so cleanup has still succeeded.
    if (!isNotFound(error)) {
      throw error;
    }
  }
}

/**
 * Starts a brand-new upload: creates the artifact, then streams every declared file to it. The
 * returned `completion` never rejects: it resolves with how the upload ended, after the cleanup a
 * cancel or failure calls for has already run. Only creating the artifact can throw, and nothing
 * exists to clean up then.
 */
export async function startLoraUpload(
  project: string,
  submission: OnboardLoraSubmission,
  options: {
    signal: AbortSignal;
    onProgress?: (progress: LoraUploadProgress) => void;
    putPart?: PutPartFn;
  },
): Promise<{ artifactName: string; completion: Promise<LoraUploadOutcome> }> {
  const { signal, onProgress, putPart = xhrPutPart } = options;
  const created = await createAdapterArtifact(
    project,
    submission.createRequest,
  );
  const artifactName = created.artifact.metadata.name;
  const completion = (async (): Promise<LoraUploadOutcome> => {
    try {
      await runUpload({
        project,
        artifactName,
        files: submission.files,
        bytesTotal: submission.totalSizeBytes,
        signal,
        onProgress,
        putPart,
      });
      const isReady = await pollUntilReady(project, artifactName, signal);
      return { status: isReady ? 'completed' : 'notReady' };
    } catch (uploadError) {
      const wasCancelled = uploadError instanceof LoraUploadCancelledError;
      try {
        await cleanUpLoraUpload(project, artifactName);
      } catch (cleanupError) {
        return {
          status: 'cleanupFailed',
          after: wasCancelled ? 'cancel' : 'failure',
          uploadError,
          cleanupError,
        };
      }
      return wasCancelled
        ? { status: 'cancelled' }
        : { status: 'failed', error: uploadError };
    }
  })();
  return { artifactName, completion };
}
