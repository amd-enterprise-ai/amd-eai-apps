// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { APIRequestError } from '@amdenterpriseai/utils/app';

import type { OnboardLoraSubmission } from '@/components/features/loras/OnboardLoraModal';
import * as artifacts from '@/lib/app/artifacts';
import type { LoraFolderFile } from '@/lib/app/loraFolder';
import {
  cleanUpLoraUpload,
  LoraUploadCancelledError,
  type LoraUploadOutcome,
  LoraUploadTransferError,
  type PutPartFn,
  startLoraUpload,
} from '@/lib/app/loraUploadManager';

vi.mock('@/lib/app/artifacts', () => ({
  createAdapterArtifact: vi.fn(),
  startMultipartUpload: vi.fn(),
  signMultipartParts: vi.fn(),
  completeMultipartUpload: vi.fn(),
  deleteAdapterArtifact: vi.fn(),
  getAdapterArtifact: vi.fn(),
  waitForAdapterArtifactRemoval: vi.fn(),
}));

const mocked = vi.mocked(artifacts);

// What the API hands out on start; the client slices by whatever it is told, so tests pin one.
const MULTIPART_PART_SIZE_BYTES = 64 * 1024 * 1024;

type SliceRange = { start: number; end: number };

// A real small File whose reported `.size` is overridden, so a "large" file that spans several
// parts doesn't require allocating real bytes for it. `slice` is replaced to record the range it
// was asked for and to hand back a blob of the size a real slice would have, so the tests can
// check that part boundaries are cut where the backend expects them.
function fakeFile(
  relativePath: string,
  sizeBytes: number,
): LoraFolderFile & { slices: SliceRange[] } {
  const name = relativePath.split('/').pop() ?? relativePath;
  const file = new File([new Uint8Array(1)], name);
  const slices: SliceRange[] = [];
  Object.defineProperty(file, 'size', { value: sizeBytes, configurable: true });
  file.slice = (start = 0, end = sizeBytes) => {
    slices.push({ start, end });
    const blob = new Blob([]);
    const length = Math.max(0, Math.min(end, sizeBytes) - start);
    Object.defineProperty(blob, 'size', { value: length });
    return blob;
  };
  return { relativePath, file, slices };
}

function submissionWith(files: LoraFolderFile[]): OnboardLoraSubmission {
  return {
    files,
    folderName: 'my-lora',
    totalSizeBytes: files.reduce((sum, entry) => sum + entry.file.size, 0),
    createRequest: {
      type: 'adapter',
      source: { type: 'upload' },
      modelId: 'example-org/my-adapter',
      compatibleWith: ['example-org/example-model'],
      rank: 16,
      displayName: 'My Adapter',
      description: null,
      hyperparameters: {
        batchSize: null,
        epochs: null,
        learningRate: null,
        lora: { rank: 16, alpha: 32, dropout: 0.1 },
      },
      files: files.map((entry) => entry.relativePath),
    },
  };
}

function readyArtifact(name: string) {
  return {
    storage: { readiness: 'Ready' as const, uri: `s3://bucket/${name}/` },
    artifact: {
      metadata: { name },
      spec: {},
      apiVersion: 'v1',
      kind: 'AIMArtifact',
    },
  };
}

function createdArtifact(name: string) {
  return {
    storage: { readiness: 'NotReady' },
    artifact: { metadata: { name } },
  } as never;
}

function neverEndingPutPart(): PutPartFn {
  // Mirrors xhrPutPart's own contract: reject immediately for a signal that is already
  // aborted, rather than only reacting to a future 'abort' event that may never come.
  return vi.fn().mockImplementation(
    (_url, _blob, signal: AbortSignal) =>
      new Promise((_resolve, reject) => {
        if (signal.aborted) {
          reject(new LoraUploadCancelledError());
          return;
        }
        signal.addEventListener('abort', () =>
          reject(new LoraUploadCancelledError()),
        );
      }),
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mocked.getAdapterArtifact.mockResolvedValue(
    readyArtifact('adapter-test') as never,
  );
  mocked.waitForAdapterArtifactRemoval.mockResolvedValue(undefined);
  mocked.deleteAdapterArtifact.mockResolvedValue(undefined);
  mocked.completeMultipartUpload.mockResolvedValue(undefined);
  mocked.startMultipartUpload.mockResolvedValue({
    uploadId: 'upload-1',
    partSizeBytes: MULTIPART_PART_SIZE_BYTES,
  });
  mocked.signMultipartParts.mockImplementation(
    async (_project, _name, request) => ({
      parts: request.partNumbers.map((partNumber) => ({
        partNumber,
        method: 'PUT' as const,
        url: `https://storage/${request.path}/part-${partNumber}`,
        expiresAt: '2099-01-01T00:00:00Z',
      })),
    }),
  );
});

describe('startLoraUpload', () => {
  it('sends every file as its own multipart upload, however small', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-small'),
    );
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"abc"' });
    const files = [
      fakeFile('adapter_config.json', 100),
      fakeFile('adapter_model.safetensors', 200),
    ];
    const onProgress = vi.fn();

    const handle = await startLoraUpload('project1', submissionWith(files), {
      signal: new AbortController().signal,
      onProgress,
      putPart,
    });
    await handle.completion;

    expect(mocked.startMultipartUpload).toHaveBeenCalledTimes(2);
    expect(putPart).toHaveBeenCalledTimes(2);
    expect(mocked.completeMultipartUpload).toHaveBeenCalledWith(
      'project1',
      'adapter-small',
      {
        path: 'adapter_config.json',
        uploadId: 'upload-1',
        parts: [{ number: 1, etag: '"abc"' }],
      },
    );
    expect(onProgress).toHaveBeenLastCalledWith({
      bytesUploaded: 300,
      bytesTotal: 300,
    });
  });

  it('uploads an empty file as a single empty part', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-empty'),
    );
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"empty"' });

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('README.md', 0)]),
      { signal: new AbortController().signal, putPart },
    );
    await handle.completion;

    expect(mocked.startMultipartUpload).toHaveBeenCalledWith(
      'project1',
      'adapter-empty',
      { path: 'README.md' },
    );
    expect(mocked.signMultipartParts).toHaveBeenCalledWith(
      'project1',
      'adapter-empty',
      expect.objectContaining({ partNumbers: [1] }),
      { signal: expect.any(AbortSignal) },
    );
    expect(putPart).toHaveBeenCalledTimes(1);
  });

  it('splits a file larger than one part into several parts and completes them in one call', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-large'),
    );
    const putPart: PutPartFn = vi
      .fn()
      .mockResolvedValue({ etag: '"part-etag"' });
    const weights = fakeFile(
      'adapter_model.safetensors',
      MULTIPART_PART_SIZE_BYTES + 10,
    );

    const handle = await startLoraUpload(
      'project1',
      submissionWith([weights]),
      { signal: new AbortController().signal, putPart },
    );
    await handle.completion;

    expect(mocked.startMultipartUpload).toHaveBeenCalledWith(
      'project1',
      'adapter-large',
      { path: 'adapter_model.safetensors' },
    );
    expect(putPart).toHaveBeenCalledTimes(2);
    const completeCall = mocked.completeMultipartUpload.mock.calls[0][2];
    expect(completeCall.parts).toHaveLength(2);
    expect(
      completeCall.parts.map((part: { number: number }) => part.number).sort(),
    ).toEqual([1, 2]);
    expect(weights.slices).toEqual([
      { start: 0, end: MULTIPART_PART_SIZE_BYTES },
      { start: MULTIPART_PART_SIZE_BYTES, end: 2 * MULTIPART_PART_SIZE_BYTES },
    ]);
    const sentSizes = vi
      .mocked(putPart)
      .mock.calls.map(([, blob]) => blob.size)
      .sort((a, b) => b - a);
    expect(sentSizes).toEqual([MULTIPART_PART_SIZE_BYTES, 10]);
  });

  it('slices by the part size the server returns rather than a size of its own', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-server-part-size'),
    );
    mocked.startMultipartUpload.mockResolvedValue({
      uploadId: 'upload-1',
      partSizeBytes: 100,
    });
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"e"' });
    const weights = fakeFile('adapter_model.safetensors', 250);

    const handle = await startLoraUpload(
      'project1',
      submissionWith([weights]),
      { signal: new AbortController().signal, putPart },
    );

    expect(await handle.completion).toEqual({ status: 'completed' });
    expect(weights.slices).toEqual([
      { start: 0, end: 100 },
      { start: 100, end: 200 },
      { start: 200, end: 300 },
    ]);
    expect(putPart).toHaveBeenCalledTimes(3);
  });

  it.each([0, -1, 1.5, Number.NaN])(
    'fails and cleans up when the server returns an unusable part size (%s)',
    async (partSizeBytes) => {
      mocked.createAdapterArtifact.mockResolvedValue(
        createdArtifact('adapter-bad-part-size'),
      );
      mocked.startMultipartUpload.mockResolvedValue({
        uploadId: 'upload-1',
        partSizeBytes,
      });
      const putPart: PutPartFn = vi.fn();

      const handle = await startLoraUpload(
        'project1',
        submissionWith([fakeFile('tokenizer.json', 50)]),
        { signal: new AbortController().signal, putPart },
      );

      expect(await handle.completion).toEqual({
        status: 'failed',
        error: expect.any(LoraUploadTransferError),
      });
      expect(putPart).not.toHaveBeenCalled();
      expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
        'project1',
        'adapter-bad-part-size',
      );
    },
  );

  it('uploads the smallest file first, so a rejection surfaces before the weights are sent', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-order'),
    );
    const started: string[] = [];
    mocked.startMultipartUpload.mockImplementation(async (_p, _n, request) => {
      started.push(request.path);
      return {
        uploadId: `upload-${request.path}`,
        partSizeBytes: MULTIPART_PART_SIZE_BYTES,
      };
    });
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"e"' });

    const handle = await startLoraUpload(
      'project1',
      submissionWith([
        fakeFile('adapter_model.safetensors', 5000),
        fakeFile('tokenizer.json', 50),
      ]),
      { signal: new AbortController().signal, putPart },
    );
    await handle.completion;

    expect(started).toEqual(['tokenizer.json', 'adapter_model.safetensors']);
  });

  it('fails and cleans up when object storage returns no ETag for a part', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-no-etag'),
    );
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: null });

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('tokenizer.json', 50)]),
      { signal: new AbortController().signal, putPart },
    );

    expect(await handle.completion).toEqual({
      status: 'failed',
      error: expect.objectContaining({
        message: expect.stringMatching(/no ETag/),
      }),
    });
    expect(mocked.completeMultipartUpload).not.toHaveBeenCalled();
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-no-etag',
    );
  });

  it('cancelling an in-flight upload deletes the artifact and reports it cancelled', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-cancel'),
    );
    const controller = new AbortController();
    const putPart = neverEndingPutPart();

    const handle = await startLoraUpload(
      'project1',
      submissionWith([
        fakeFile('adapter_model.safetensors', MULTIPART_PART_SIZE_BYTES + 1),
      ]),
      { signal: controller.signal, putPart },
    );
    // Cancelling is only an in-flight cancel once a part transfer is actually running.
    await vi.waitFor(() => expect(putPart).toHaveBeenCalled());
    const inFlightSignal = vi.mocked(putPart).mock.calls[0][2];
    expect(inFlightSignal.aborted).toBe(false);
    controller.abort();

    expect(await handle.completion).toEqual({ status: 'cancelled' });
    expect(inFlightSignal.aborted).toBe(true);
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-cancel',
    );
    expect(mocked.waitForAdapterArtifactRemoval).toHaveBeenCalledWith(
      'project1',
      'adapter-cancel',
    );
  });

  it('surfaces a cleanup failure distinctly from the cancellation itself', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-cleanup-fails'),
    );
    mocked.deleteAdapterArtifact.mockRejectedValue(
      new Error('object storage unreachable'),
    );
    const controller = new AbortController();

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('adapter_config.json', 50)]),
      { signal: controller.signal, putPart: neverEndingPutPart() },
    );
    controller.abort();

    expect(await handle.completion).toEqual({
      status: 'cleanupFailed',
      after: 'cancel',
      uploadError: expect.any(LoraUploadCancelledError),
      cleanupError: new Error('object storage unreachable'),
    });
  });

  it('keeps the failure that ended the upload when cleanup fails as well', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-both-fail'),
    );
    mocked.deleteAdapterArtifact.mockRejectedValue(
      new Error('object storage unreachable'),
    );
    const transferFailure = new LoraUploadTransferError(
      'Upload failed',
      'status',
      400,
    );

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('adapter_config.json', 50)]),
      {
        signal: new AbortController().signal,
        putPart: vi.fn().mockRejectedValue(transferFailure),
      },
    );

    expect(await handle.completion).toEqual({
      status: 'cleanupFailed',
      after: 'failure',
      uploadError: transferFailure,
      cleanupError: new Error('object storage unreachable'),
    });
  });
});

describe('cancelling while a short control call is in flight', () => {
  // A deferred call stands in for a request the server is still processing when the user cancels.
  function deferred<T>() {
    let resolve: (value: T) => void = () => {};
    const promise = new Promise<T>((r) => {
      resolve = r;
    });
    return { promise, resolve };
  }

  const settleMacrotask = () => new Promise((r) => setTimeout(r, 0));

  it('does not delete the artifact until an in-flight start has settled', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-start-race'),
    );
    const start = deferred<{ uploadId: string; partSizeBytes: number }>();
    mocked.startMultipartUpload.mockReturnValue(start.promise);
    const controller = new AbortController();

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('tokenizer.json', 50)]),
      { signal: controller.signal, putPart: vi.fn() },
    );
    await vi.waitFor(() =>
      expect(mocked.startMultipartUpload).toHaveBeenCalled(),
    );
    controller.abort();
    await settleMacrotask();

    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
    // The request is left to finish rather than being aborted mid-flight.
    expect(mocked.startMultipartUpload.mock.calls[0]).toHaveLength(3);

    start.resolve({
      uploadId: 'upload-late',
      partSizeBytes: MULTIPART_PART_SIZE_BYTES,
    });

    expect(await handle.completion).toEqual({ status: 'cancelled' });
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-start-race',
    );
    expect(mocked.signMultipartParts).not.toHaveBeenCalled();
  });

  it('does not delete the artifact until an in-flight completion has settled', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-complete-race'),
    );
    const completion = deferred<undefined>();
    mocked.completeMultipartUpload.mockReturnValue(completion.promise);
    const controller = new AbortController();

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('tokenizer.json', 50)]),
      {
        signal: controller.signal,
        putPart: vi.fn().mockResolvedValue({ etag: '"ok"' }),
      },
    );
    await vi.waitFor(() =>
      expect(mocked.completeMultipartUpload).toHaveBeenCalled(),
    );
    controller.abort();
    await settleMacrotask();

    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
    expect(mocked.completeMultipartUpload.mock.calls[0]).toHaveLength(3);

    completion.resolve(undefined);

    expect(await handle.completion).toEqual({ status: 'cancelled' });
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-complete-race',
    );
  });
});

describe('part workers', () => {
  it('stops sibling parts when one part fails, and reports the original failure', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-siblings'),
    );
    const siblingSignals: AbortSignal[] = [];
    const putPart: PutPartFn = vi.fn().mockImplementation(
      (url: string, _blob, signal: AbortSignal) =>
        new Promise((_resolve, reject) => {
          if (url.endsWith('part-1')) {
            reject(new LoraUploadTransferError('Upload failed', 'status', 400));
            return;
          }
          siblingSignals.push(signal);
          signal.addEventListener('abort', () =>
            reject(new LoraUploadCancelledError()),
          );
        }),
    );

    const handle = await startLoraUpload(
      'project1',
      submissionWith([
        fakeFile(
          'adapter_model.safetensors',
          2 * MULTIPART_PART_SIZE_BYTES + 1,
        ),
      ]),
      { signal: new AbortController().signal, putPart },
    );

    // Completion only settles once every sibling has stopped, so this also fails by timing out
    // if the siblings are never told to abort.
    const outcome = await handle.completion;
    expect(outcome).toEqual({
      status: 'failed',
      error: expect.any(LoraUploadTransferError),
    });
    expect(
      (outcome as { error: LoraUploadTransferError }).error.statusCode,
    ).toBe(400);
    expect(siblingSignals).toHaveLength(2);
    expect(siblingSignals.every((signal) => signal.aborted)).toBe(true);
    expect(mocked.completeMultipartUpload).not.toHaveBeenCalled();
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-siblings',
    );
  });
});

describe('transient failures', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  // Fake timers only advance when told to, so the backoff between attempts is skipped by
  // running them out while the upload is in flight.
  async function settleWithTimers(
    promise: Promise<LoraUploadOutcome>,
  ): Promise<LoraUploadOutcome> {
    await vi.runAllTimersAsync();
    return promise;
  }

  async function uploadSmallFile(
    artifactName: string,
    putPart: PutPartFn,
  ): Promise<{ completion: Promise<LoraUploadOutcome> }> {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact(artifactName),
    );
    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('tokenizer.json', 50)]),
      { signal: new AbortController().signal, putPart },
    );
    return { completion: handle.completion };
  }

  it('signs a fresh URL for the retry after a 403', async () => {
    const putPart: PutPartFn = vi
      .fn()
      .mockRejectedValueOnce(
        new LoraUploadTransferError('Upload failed', 'status', 403),
      )
      .mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile('adapter-retry', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({ status: 'completed' });
    // One lookahead batch plus one fresh signature for the retry.
    expect(mocked.signMultipartParts).toHaveBeenCalledTimes(2);
    expect(putPart).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['a 503', new LoraUploadTransferError('Upload failed', 'status', 503)],
    ['a 429', new LoraUploadTransferError('Upload failed', 'status', 429)],
    ['a 408', new LoraUploadTransferError('Upload failed', 'status', 408)],
    ['a dropped connection', new LoraUploadTransferError('Dropped', 'network')],
  ])('retries a part that failed with %s', async (_label, failure) => {
    const putPart: PutPartFn = vi
      .fn()
      .mockRejectedValueOnce(failure)
      .mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile('adapter-transient', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({ status: 'completed' });
    expect(putPart).toHaveBeenCalledTimes(2);
    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
  });

  it('retries starting a file that failed with a server error', async () => {
    mocked.startMultipartUpload.mockRejectedValueOnce(
      new APIRequestError('Failed to start multipart upload', 503),
    );
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile(
      'adapter-start-retry',
      putPart,
    );
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({ status: 'completed' });
    expect(mocked.startMultipartUpload).toHaveBeenCalledTimes(2);
    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
  });

  it('never reports progress going backwards when a part is retried', async () => {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-progress'),
    );
    const putPart: PutPartFn = vi
      .fn<PutPartFn>()
      .mockImplementationOnce(async (_url, _blob, _signal, onProgress) => {
        onProgress(30);
        throw new LoraUploadTransferError('Upload failed', 'status', 503);
      })
      .mockImplementationOnce(async (_url, _blob, _signal, onProgress) => {
        onProgress(10);
        return { etag: '"ok"' };
      });
    const reported: number[] = [];

    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('tokenizer.json', 50)]),
      {
        signal: new AbortController().signal,
        putPart,
        onProgress: ({ bytesUploaded }) => reported.push(bytesUploaded),
      },
    );
    const outcome = await settleWithTimers(handle.completion);

    expect(outcome).toEqual({ status: 'completed' });
    expect(reported).toContain(30);
    expect(reported).toEqual([...reported].sort((a, b) => a - b));
  });

  it('retries a signing request that failed with a server error', async () => {
    mocked.signMultipartParts.mockRejectedValueOnce(
      new APIRequestError('Failed to sign multipart parts', 502),
    );
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile('adapter-sign-retry', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({ status: 'completed' });
    expect(mocked.signMultipartParts).toHaveBeenCalledTimes(2);
  });

  it('does not retry a request the server rejected as invalid', async () => {
    const putPart: PutPartFn = vi
      .fn()
      .mockRejectedValue(
        new LoraUploadTransferError('Upload failed', 'status', 400),
      );

    const { completion } = await uploadSmallFile('adapter-400', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({
      status: 'failed',
      error: expect.any(LoraUploadTransferError),
    });
    expect(putPart).toHaveBeenCalledTimes(1);
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-400',
    );
  });

  it('gives up after repeated failures and cleans up', async () => {
    const putPart: PutPartFn = vi
      .fn()
      .mockRejectedValue(
        new LoraUploadTransferError('Upload failed', 'status', 503),
      );

    const { completion } = await uploadSmallFile('adapter-503', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({
      status: 'failed',
      error: expect.any(LoraUploadTransferError),
    });
    expect(putPart).toHaveBeenCalledTimes(3);
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-503',
    );
  });

  it('keeps a failed completion terminal when the upload was never found', async () => {
    mocked.completeMultipartUpload.mockRejectedValue(
      new APIRequestError('uploadId unknown', 404),
    );
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile('adapter-no-upload', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({
      status: 'failed',
      error: expect.any(APIRequestError),
    });
    expect(mocked.completeMultipartUpload).toHaveBeenCalledTimes(1);
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalled();
  });

  it('treats a 404 on a completion retry as done when the earlier attempt may have succeeded', async () => {
    mocked.completeMultipartUpload
      .mockRejectedValueOnce(new APIRequestError('Gateway timeout', 504))
      .mockRejectedValueOnce(new APIRequestError('uploadId unknown', 404));
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile('adapter-ambiguous', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({ status: 'completed' });
    expect(mocked.completeMultipartUpload).toHaveBeenCalledTimes(2);
    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
  });

  it('does not treat a 404 as done when the earlier completion attempt was refused outright', async () => {
    mocked.completeMultipartUpload
      .mockRejectedValueOnce(new APIRequestError('Too many requests', 429))
      .mockRejectedValueOnce(new APIRequestError('uploadId unknown', 404));
    const putPart: PutPartFn = vi.fn().mockResolvedValue({ etag: '"ok"' });

    const { completion } = await uploadSmallFile('adapter-refused', putPart);
    const outcome = await settleWithTimers(completion);

    expect(outcome).toEqual({
      status: 'failed',
      error: expect.any(APIRequestError),
    });
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalled();
  });
});

describe('waiting for the adapter to become ready', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  const notReady = {
    storage: { readiness: 'NotReady' as const, uri: 's3://bucket/x/' },
    artifact: { metadata: { name: 'adapter-poll' }, spec: {} },
  } as never;

  async function uploadAndWait(
    signal: AbortSignal = new AbortController().signal,
  ): Promise<{ outcome: Promise<LoraUploadOutcome> }> {
    mocked.createAdapterArtifact.mockResolvedValue(
      createdArtifact('adapter-poll'),
    );
    const handle = await startLoraUpload(
      'project1',
      submissionWith([fakeFile('tokenizer.json', 50)]),
      {
        signal,
        putPart: vi.fn().mockResolvedValue({ etag: '"ok"' }),
      },
    );
    return { outcome: handle.completion };
  }

  it('reports the adapter as not ready, and keeps it, when it never becomes ready', async () => {
    mocked.getAdapterArtifact.mockResolvedValue(notReady);

    const { outcome } = await uploadAndWait();
    await vi.runAllTimersAsync();

    expect(await outcome).toEqual({ status: 'notReady' });
    expect(mocked.getAdapterArtifact.mock.calls.length).toBeGreaterThan(1);
    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
  });

  it('keeps the uploaded adapter when status checks keep failing transiently', async () => {
    mocked.getAdapterArtifact.mockRejectedValue(
      new APIRequestError('Failed to get adapter', 503),
    );

    const { outcome } = await uploadAndWait();
    await vi.runAllTimersAsync();

    expect(await outcome).toEqual({ status: 'notReady' });
    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
  });

  it('keeps polling through a transient status failure until the adapter is ready', async () => {
    mocked.getAdapterArtifact
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(new APIRequestError('Failed to get adapter', 500))
      .mockResolvedValueOnce(notReady)
      .mockResolvedValue(readyArtifact('adapter-poll') as never);

    const { outcome } = await uploadAndWait();
    await vi.runAllTimersAsync();

    expect(await outcome).toEqual({ status: 'completed' });
    expect(mocked.deleteAdapterArtifact).not.toHaveBeenCalled();
  });

  it('fails and cleans up when the adapter has disappeared', async () => {
    mocked.getAdapterArtifact.mockRejectedValue(
      new APIRequestError('Failed to get adapter', 404),
    );

    const { outcome } = await uploadAndWait();
    await vi.runAllTimersAsync();

    expect(await outcome).toEqual({
      status: 'failed',
      error: expect.any(APIRequestError),
    });
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-poll',
    );
  });

  it('stops waiting as soon as the upload is cancelled', async () => {
    mocked.getAdapterArtifact.mockResolvedValue(notReady);
    const controller = new AbortController();

    const { outcome } = await uploadAndWait(controller.signal);
    await vi.advanceTimersByTimeAsync(1);
    controller.abort();
    await vi.advanceTimersByTimeAsync(1);

    expect(await outcome).toEqual({ status: 'cancelled' });
    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-poll',
    );
  });
});

describe('cleanUpLoraUpload', () => {
  it('deletes the artifact and waits for it to disappear', async () => {
    await cleanUpLoraUpload('project1', 'adapter-1');

    expect(mocked.deleteAdapterArtifact).toHaveBeenCalledWith(
      'project1',
      'adapter-1',
    );
    expect(mocked.waitForAdapterArtifactRemoval).toHaveBeenCalledWith(
      'project1',
      'adapter-1',
    );
  });

  it('treats an already-deleted artifact as a successful cleanup', async () => {
    const { APIRequestError } = await import('@amdenterpriseai/utils/app');
    mocked.deleteAdapterArtifact.mockRejectedValue(
      new APIRequestError('not found', 404),
    );

    await expect(
      cleanUpLoraUpload('project1', 'adapter-gone'),
    ).resolves.toBeUndefined();
  });

  it('does not report cleanup as done when the delete genuinely fails', async () => {
    mocked.deleteAdapterArtifact.mockRejectedValue(new Error('network error'));

    await expect(cleanUpLoraUpload('project1', 'adapter-1')).rejects.toThrow(
      'network error',
    );
  });
});
