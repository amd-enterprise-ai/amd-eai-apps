// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { APIRequestError } from '@amdenterpriseai/utils/app';

import {
  apiClient,
  getApiClientErrorMessage,
  readErrorBodyMessage,
} from '@/lib/api-client';
import type { components, operations } from '@/types/api';
import {
  ARTIFACT_DESCRIPTION_ANNOTATION,
  type LoraAdapter,
  SUBMITTER_ANNOTATION,
} from '@/types/artifacts';
import { AIM_DISPLAY_NAME_ANNOTATION } from '@/types/aims';

import { fetchAllPages } from './pagination';

/** Matches the paginated loader's bound so a single view can't burst the API. */
const ADAPTER_LOOKUP_CONCURRENCY = 4;

type ArtifactResponse = components['schemas']['ArtifactResponse'];
type ListArtifactsQuery = NonNullable<
  operations['list_artifacts_endpoint_v1_projects__project__artifacts_get']['parameters']['query']
>;
type CreateArtifactRequest = components['schemas']['CreateArtifactRequest'];
type CreateArtifactResponse = components['schemas']['CreateArtifactResponse'];
type StartMultipartUploadRequest =
  components['schemas']['StartMultipartUploadRequest'];
type StartMultipartUploadResponse =
  components['schemas']['StartMultipartUploadResponse'];
type SignMultipartPartsRequest =
  components['schemas']['SignMultipartPartsRequest'];
type SignMultipartPartsResponse =
  components['schemas']['SignMultipartPartsResponse'];
type CompleteMultipartUploadRequest =
  components['schemas']['CompleteMultipartUploadRequest'];

/** Lets a caller that can be cancelled (the background upload) stop a request already in flight. */
type AbortableRequestOptions = { signal?: AbortSignal };

const toLoraAdapter = (item: ArtifactResponse): LoraAdapter => {
  const { metadata, spec, status } = item.artifact;
  const annotations = metadata.annotations ?? {};
  return {
    id: metadata.uid ?? metadata.name,
    name: metadata.name,
    displayName: annotations[AIM_DISPLAY_NAME_ANNOTATION] ?? metadata.name,
    description: annotations[ARTIFACT_DESCRIPTION_ANNOTATION],
    modelId: spec?.modelId,
    compatibleWith: spec?.compatibleWith ?? [],
    rank: spec?.rank,
    status: status?.status,
    readiness: item.storage.readiness,
    uri: item.storage.uri,
    createdAt: metadata.creationTimestamp,
    createdBy: annotations[SUBMITTER_ANNOTATION],
    servable: item.servable,
  };
};

export const listAdapterArtifacts = async (
  projectId: string,
  options: Pick<ListArtifactsQuery, 'page' | 'pageSize' | 'servableBy'> = {},
): Promise<{
  pagination: components['schemas']['PaginationMetadata'];
  data: LoraAdapter[];
}> => {
  const { page = 1, pageSize = 10, servableBy } = options;
  const { data, error, response } = await apiClient.GET(
    '/api/projects/{project}/artifacts',
    {
      params: {
        path: { project: projectId },
        query: { page, pageSize, type: ['adapter'], servableBy },
      },
    },
  );
  if (error || !data) {
    throw new APIRequestError(
      `Failed to list adapters: ${getApiClientErrorMessage(error, response)}`,
      response.status,
    );
  }
  return {
    pagination: data.pagination,
    data: data.data.map(toLoraAdapter),
  };
};

export const listAllAdapterArtifacts = (
  projectId: string,
  /** Deployment whose resolved profile decides `servable` on each row. */
  servableBy?: string,
): Promise<LoraAdapter[]> =>
  fetchAllPages<LoraAdapter>((page, pageSize) =>
    listAdapterArtifacts(projectId, { page, pageSize, servableBy }),
  );

export const getAdapterArtifact = async (
  projectId: string,
  name: string,
  { signal }: AbortableRequestOptions = {},
): Promise<ArtifactResponse> => {
  const { data, error, response } = await apiClient.GET(
    '/api/projects/{project}/artifacts/{name}',
    { params: { path: { project: projectId, name } }, signal },
  );
  if (error || !data) {
    throw new APIRequestError(
      `Failed to get adapter: ${getApiClientErrorMessage(error, response)}`,
      response.status,
    );
  }
  return data;
};

export const getAdapterArtifacts = async (
  projectId: string,
  names: string[],
): Promise<LoraAdapter[]> => {
  const adapters: LoraAdapter[] = [];
  // A deployment may serve up to MAX_LORA_ADAPTERS adapters, so the by-name
  // lookups run in bounded batches rather than as one burst — same reasoning
  // (and bound) as the paginated loader in ./pagination.
  for (
    let batchStart = 0;
    batchStart < names.length;
    batchStart += ADAPTER_LOOKUP_CONCURRENCY
  ) {
    const batch = names.slice(
      batchStart,
      batchStart + ADAPTER_LOOKUP_CONCURRENCY,
    );
    const results = await Promise.allSettled(
      batch.map((name) => getAdapterArtifact(projectId, name)),
    );
    for (const result of results) {
      if (result.status === 'fulfilled') {
        adapters.push(toLoraAdapter(result.value));
        continue;
      }
      // A 404 means the adapter is genuinely gone from the project, so
      // dropping it reflects reality. Any other failure (network blip, 5xx) is
      // transient and must not be mistaken for removal — surfacing it lets the
      // query report an error and retry instead of silently hiding a
      // still-attached adapter.
      const error = result.reason;
      if (error instanceof APIRequestError && error.statusCode === 404) {
        continue;
      }
      throw error;
    }
  }
  return adapters;
};

export const createAdapterArtifact = async (
  projectId: string,
  request: CreateArtifactRequest,
): Promise<CreateArtifactResponse> => {
  const { data, error, response } = await apiClient.POST(
    '/api/projects/{project}/artifacts',
    { params: { path: { project: projectId } }, body: request },
  );
  if (error || !data) {
    throw new APIRequestError(
      `Failed to create adapter: ${getApiClientErrorMessage(error, response)}`,
      response.status,
    );
  }
  return data;
};

export const startMultipartUpload = async (
  projectId: string,
  name: string,
  request: StartMultipartUploadRequest,
  { signal }: AbortableRequestOptions = {},
): Promise<StartMultipartUploadResponse> => {
  const { data, error, response } = await apiClient.POST(
    '/api/projects/{project}/artifacts/{name}/multipart',
    { params: { path: { project: projectId, name } }, body: request, signal },
  );
  if (error || !data) {
    throw new APIRequestError(
      `Failed to start multipart upload: ${getApiClientErrorMessage(error, response)}`,
      response.status,
    );
  }
  return data;
};

export const signMultipartParts = async (
  projectId: string,
  name: string,
  request: SignMultipartPartsRequest,
  { signal }: AbortableRequestOptions = {},
): Promise<SignMultipartPartsResponse> => {
  const { data, error, response } = await apiClient.POST(
    '/api/projects/{project}/artifacts/{name}/multipart/parts',
    { params: { path: { project: projectId, name } }, body: request, signal },
  );
  if (error || !data) {
    throw new APIRequestError(
      `Failed to sign multipart parts: ${getApiClientErrorMessage(error, response)}`,
      response.status,
    );
  }
  return data;
};

export const completeMultipartUpload = async (
  projectId: string,
  name: string,
  request: CompleteMultipartUploadRequest,
  { signal }: AbortableRequestOptions = {},
): Promise<void> => {
  const { error, response } = await apiClient.POST(
    '/api/projects/{project}/artifacts/{name}/multipart/complete',
    { params: { path: { project: projectId, name } }, body: request, signal },
  );
  if (!response.ok) {
    throw new APIRequestError(
      `Failed to complete multipart upload: ${getApiClientErrorMessage(error, response)}`,
      response.status,
    );
  }
};

export const deleteAdapterArtifact = async (
  projectId: string,
  name: string,
): Promise<void> => {
  const { error, response } = await apiClient.DELETE(
    '/api/projects/{project}/artifacts/{name}',
    { params: { path: { project: projectId, name }, query: {} } },
  );
  if (!response.ok) {
    throw new APIRequestError(
      getApiClientErrorMessage(error, response),
      response.status,
    );
  }
};

/** An export the API refused before streaming; a 429 may carry how long to wait. */
export class AdapterExportRefusedError extends APIRequestError {
  retryAfterSeconds?: number;

  constructor(message: string, statusCode: number, retryAfterSeconds?: number) {
    super(message, statusCode);
    this.name = 'AdapterExportRefusedError';
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/** Reads `Retry-After` as whole seconds; an absent, non-numeric or non-positive value means no hint. */
const parseRetryAfterSeconds = (response: Response): number | undefined => {
  const raw = response.headers.get('Retry-After');
  if (!raw || !/^\d+$/.test(raw.trim())) return undefined;
  const seconds = Number(raw);
  return seconds > 0 ? seconds : undefined;
};

/**
 * Reads the message of a refusal the page fetched itself, or an empty string
 * when the response carries none. The API reports its errors as `{ detail }`,
 * which the shared `getErrorMessage` does not read, so the body is drained here
 * and handed to the field precedence the typed client uses. A plain-text body
 * is taken as the message; markup, as a gateway's error page, is not, since it
 * would reach the user's toast as a wall of tags. The empty result is left for
 * the caller to replace with its localized text, because behind HTTP/2 the
 * status text is empty too.
 */
const readRefusalMessage = async (response: Response): Promise<string> => {
  let body: unknown;
  try {
    const text = await response.text();
    try {
      body = JSON.parse(text);
    } catch {
      const isPlainText = response.headers
        .get('Content-Type')
        ?.startsWith('text/plain');
      body = isPlainText ? text.trim() : undefined;
    }
  } catch {
    body = undefined;
  }
  return readErrorBodyMessage(body) ?? response.statusText;
};

/**
 * Asks for the export and drops it again without reading the archive. The API
 * takes its concurrency slot and runs every refusal check before the first body
 * byte, so a refusal arrives as an ordinary error response here. Aborting
 * afterwards disconnects the client, which is what frees the server's slot.
 */
const probeAdapterExport = async (url: string): Promise<void> => {
  const controller = new AbortController();
  try {
    const response = await fetch(url, { signal: controller.signal });
    if (response.ok) {
      // Only the headers matter, and a failed cancel changes nothing about them.
      await response.body?.cancel().catch(() => undefined);
      return;
    }
    throw new AdapterExportRefusedError(
      await readRefusalMessage(response),
      response.status,
      response.status === 429 ? parseRetryAfterSeconds(response) : undefined,
    );
  } finally {
    controller.abort();
  }
};

/**
 * Starts the adapter export, rejecting with {@link AdapterExportRefusedError}
 * when the API refuses it (busy, not found, not allowed, not ready). A refusal
 * is only visible to a request the page can read, so the export is probed with
 * a fetch first. The archive can be a gigabyte or more, so it is deliberately
 * not fetched into a blob: once the probe passes, a plain link hands the real
 * request to the browser's download manager, which streams it to disk, shows
 * its own progress, and authenticates with the same-origin session cookie.
 */
export const exportAdapterArtifact = async (
  projectId: string,
  name: string,
): Promise<void> => {
  const url = `/api/projects/${encodeURIComponent(projectId)}/artifacts/${encodeURIComponent(name)}/export`;
  await probeAdapterExport(url);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = '';
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
};

const ARTIFACT_REMOVAL_POLL_INTERVAL_MS = 500;
const ARTIFACT_REMOVAL_POLL_ATTEMPTS = 10;

/**
 * Waits for an adapter deleted via {@link deleteAdapterArtifact} to actually
 * disappear. The delete endpoint returns 202 once removal of the underlying
 * AIMArtifact CR is accepted, not once it has finished, so a caller that
 * refetches the adapter list immediately after can still see the artifact
 * briefly. Resolves silently if the artifact still exists once polling
 * attempts are exhausted, leaving reconciliation to the caller's own refresh.
 */
export const waitForAdapterArtifactRemoval = async (
  projectId: string,
  name: string,
): Promise<void> => {
  for (
    let attempt = 0;
    attempt < ARTIFACT_REMOVAL_POLL_ATTEMPTS;
    attempt += 1
  ) {
    try {
      await getAdapterArtifact(projectId, name);
    } catch (error) {
      if (error instanceof APIRequestError && error.statusCode === 404) {
        return;
      }
      throw error;
    }
    await new Promise((resolve) =>
      setTimeout(resolve, ARTIFACT_REMOVAL_POLL_INTERVAL_MS),
    );
  }
};
