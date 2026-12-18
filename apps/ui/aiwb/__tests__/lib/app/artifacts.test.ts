// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { APIRequestError } from '@amdenterpriseai/utils/app';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  completeMultipartUpload,
  createAdapterArtifact,
  deleteAdapterArtifact,
  exportAdapterArtifact,
  getAdapterArtifact,
  getAdapterArtifacts,
  listAllAdapterArtifacts,
  listAdapterArtifacts,
  signMultipartParts,
  startMultipartUpload,
  waitForAdapterArtifactRemoval,
} from '@/lib/app/artifacts';

const mockGET = vi.fn();
const mockPOST = vi.fn();
const mockDELETE = vi.fn();

vi.mock('@/lib/api-client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api-client')>();
  return {
    ...actual,
    apiClient: {
      GET: (...args: unknown[]) => mockGET(...args),
      POST: (...args: unknown[]) => mockPOST(...args),
      DELETE: (...args: unknown[]) => mockDELETE(...args),
    },
  };
});

const artifact = {
  storage: {
    uri: 's3://example-bucket/project/adapters/adapter-1/',
    registration: 'Registered',
    readiness: 'NotReady',
  },
  artifact: {
    metadata: {
      name: 'adapter-1',
      namespace: 'project',
      uid: 'adapter-uid',
      annotations: {
        'airm.silogen.ai/submitter': 'user@example.com',
        'aiwb.apps.eai.amd.com/description': 'Customer support adapter',
        'aiwb.apps.eai.amd.com/display-name': 'Support LoRA',
      },
      creationTimestamp: '2026-08-11T12:31:31Z',
    },
    spec: {
      type: 'adapter',
      modelId: 'example-org/support-lora',
      compatibleWith: ['example-org/base-model'],
      rank: 16,
    },
    status: {
      status: 'Ready',
    },
  },
};

const okData = (data: unknown) => ({
  data,
  error: undefined,
  response: { status: 200 } as Response,
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe('listAdapterArtifacts', () => {
  it('requests registered adapters with server-side pagination', async () => {
    mockGET.mockResolvedValue(
      okData({
        data: [],
        pagination: { page: 3, pageSize: 25, total: 0 },
      }),
    );

    await listAdapterArtifacts('project', { page: 3, pageSize: 25 });

    expect(mockGET).toHaveBeenCalledWith('/api/projects/{project}/artifacts', {
      params: {
        path: { project: 'project' },
        query: { page: 3, pageSize: 25, type: ['adapter'] },
      },
    });
  });

  it('maps registered artifacts without collapsing controller and storage status', async () => {
    mockGET.mockResolvedValue(
      okData({
        data: [artifact],
        pagination: { page: 1, pageSize: 10, total: 1 },
      }),
    );

    const result = await listAdapterArtifacts('project');

    expect(result.data).toEqual([
      {
        id: 'adapter-uid',
        name: 'adapter-1',
        displayName: 'Support LoRA',
        description: 'Customer support adapter',
        modelId: 'example-org/support-lora',
        compatibleWith: ['example-org/base-model'],
        rank: 16,
        status: 'Ready',
        readiness: 'NotReady',
        uri: 's3://example-bucket/project/adapters/adapter-1/',
        createdAt: '2026-08-11T12:31:31Z',
        createdBy: 'user@example.com',
      },
    ]);
  });

  it('asks the API which adapters a given deployment can serve', async () => {
    mockGET.mockResolvedValue(
      okData({ data: [], pagination: { page: 1, pageSize: 10, total: 0 } }),
    );

    await listAdapterArtifacts('project', {
      servableBy: '11111111-2222-3333-4444-555555555555',
    });

    expect(mockGET.mock.calls[0][1].params.query.servableBy).toBe(
      '11111111-2222-3333-4444-555555555555',
    );
  });

  it('leaves the deployment out of the query when no servability question is asked', async () => {
    mockGET.mockResolvedValue(
      okData({ data: [], pagination: { page: 1, pageSize: 10, total: 0 } }),
    );

    await listAdapterArtifacts('project');

    expect(mockGET.mock.calls[0][1].params.query.servableBy).toBeUndefined();
  });

  it('carries the API servability verdict through to the adapter', async () => {
    mockGET.mockResolvedValue(
      okData({
        data: [
          { ...artifact, servable: true },
          {
            ...artifact,
            servable: false,
            artifact: {
              ...artifact.artifact,
              metadata: { ...artifact.artifact.metadata, name: 'adapter-2' },
            },
          },
        ],
        pagination: { page: 1, pageSize: 10, total: 2 },
      }),
    );

    const result = await listAdapterArtifacts('project');

    expect(result.data.map(({ servable }) => servable)).toEqual([true, false]);
  });

  it('keeps an unanswered servability question distinct from a negative answer', async () => {
    mockGET.mockResolvedValue(
      okData({
        data: [{ ...artifact, servable: null }],
        pagination: { page: 1, pageSize: 10, total: 1 },
      }),
    );

    const result = await listAdapterArtifacts('project');

    // Null is the API saying it was not asked; reading it as false would let a
    // picker hide an adapter it has no verdict on.
    expect(result.data[0]!.servable).toBeNull();
  });

  it('throws when the adapter list request fails', async () => {
    mockGET.mockResolvedValue({
      data: undefined,
      error: { detail: 'boom' },
      response: { status: 500, statusText: 'Server Error' } as Response,
    });

    await expect(listAdapterArtifacts('project')).rejects.toThrow(
      'Failed to list adapters: boom',
    );
  });
});

describe('listAllAdapterArtifacts', () => {
  it('walks every page and returns all registered adapters', async () => {
    mockGET
      .mockResolvedValueOnce(
        okData({
          data: [artifact],
          pagination: { page: 1, pageSize: 100, total: 101 },
        }),
      )
      .mockResolvedValueOnce(
        okData({
          data: [
            {
              ...artifact,
              artifact: {
                ...artifact.artifact,
                metadata: {
                  ...artifact.artifact.metadata,
                  name: 'adapter-2',
                  uid: 'adapter-uid-2',
                },
              },
            },
          ],
          pagination: { page: 2, pageSize: 100, total: 101 },
        }),
      );

    const result = await listAllAdapterArtifacts('project');

    expect(result.map(({ name }) => name)).toEqual(['adapter-1', 'adapter-2']);
    expect(mockGET).toHaveBeenCalledTimes(2);
    expect(mockGET.mock.calls[0][1].params.query.page).toBe(1);
    expect(mockGET.mock.calls[1][1].params.query.page).toBe(2);
  });

  it('asks the same servability question on every page it walks', async () => {
    mockGET
      .mockResolvedValueOnce(
        okData({
          data: [artifact],
          pagination: { page: 1, pageSize: 100, total: 101 },
        }),
      )
      .mockResolvedValueOnce(
        okData({
          data: [artifact],
          pagination: { page: 2, pageSize: 100, total: 101 },
        }),
      );

    await listAllAdapterArtifacts('project', 'deployment-id');

    expect(
      mockGET.mock.calls.map((call) => call[1].params.query.servableBy),
    ).toEqual(['deployment-id', 'deployment-id']);
  });
});

describe('getAdapterArtifact', () => {
  it('gets a registered adapter by resource name', async () => {
    mockGET.mockResolvedValue(okData(artifact));

    await expect(getAdapterArtifact('project', 'adapter-1')).resolves.toEqual(
      artifact,
    );
    expect(mockGET).toHaveBeenCalledWith(
      '/api/projects/{project}/artifacts/{name}',
      {
        params: {
          path: { project: 'project', name: 'adapter-1' },
        },
      },
    );
  });

  it('throws when the adapter details request fails', async () => {
    mockGET.mockResolvedValue({
      data: undefined,
      error: { detail: 'Adapter not found' },
      response: { status: 404, statusText: 'Not Found' } as Response,
    });

    await expect(getAdapterArtifact('project', 'missing')).rejects.toThrow(
      'Failed to get adapter: Adapter not found',
    );
  });
});

describe('getAdapterArtifacts', () => {
  it('drops adapters removed from the project without listing every adapter', async () => {
    mockGET.mockResolvedValueOnce(okData(artifact)).mockResolvedValueOnce({
      data: undefined,
      error: { detail: 'Adapter not found' },
      response: { status: 404, statusText: 'Not Found' } as Response,
    });

    await expect(
      getAdapterArtifacts('project', ['adapter-1', 'missing']),
    ).resolves.toEqual([
      expect.objectContaining({
        name: 'adapter-1',
        displayName: 'Support LoRA',
        rank: 16,
      }),
    ]);
    expect(mockGET).toHaveBeenCalledTimes(2);
    expect(mockGET).toHaveBeenNthCalledWith(
      1,
      '/api/projects/{project}/artifacts/{name}',
      { params: { path: { project: 'project', name: 'adapter-1' } } },
    );
  });

  it('bounds in-flight lookups rather than bursting one request per adapter', async () => {
    let inFlight = 0;
    let peakInFlight = 0;
    mockGET.mockImplementation(async () => {
      inFlight += 1;
      peakInFlight = Math.max(peakInFlight, inFlight);
      await new Promise((resolve) => setTimeout(resolve, 0));
      inFlight -= 1;
      return okData(artifact);
    });
    const names = Array.from({ length: 12 }, (_, index) => `adapter-${index}`);

    await expect(getAdapterArtifacts('project', names)).resolves.toHaveLength(
      12,
    );

    expect(mockGET).toHaveBeenCalledTimes(12);
    expect(peakInFlight).toBeLessThanOrEqual(4);
  });

  it('surfaces a transient fetch failure instead of hiding a still-attached adapter', async () => {
    mockGET.mockResolvedValueOnce(okData(artifact)).mockResolvedValueOnce({
      data: undefined,
      error: { detail: 'Service unavailable' },
      response: { status: 503, statusText: 'Service Unavailable' } as Response,
    });

    await expect(
      getAdapterArtifacts('project', ['adapter-1', 'adapter-2']),
    ).rejects.toThrow('Service unavailable');
  });
});

describe('deleteAdapterArtifact', () => {
  it('deletes a registered adapter by resource name', async () => {
    mockDELETE.mockResolvedValue({
      error: undefined,
      response: { ok: true, status: 202 } as Response,
    });

    await deleteAdapterArtifact('project', 'adapter-1');

    expect(mockDELETE).toHaveBeenCalledWith(
      '/api/projects/{project}/artifacts/{name}',
      {
        params: {
          path: { project: 'project', name: 'adapter-1' },
          query: {},
        },
      },
    );
  });

  it('surfaces the blocking deployment detail from a conflict', async () => {
    mockDELETE.mockResolvedValue({
      error: {
        detail:
          "Artifact 'adapter-1' is referenced by AIMService(s): deployment-1.",
      },
      response: { ok: false, status: 409 } as Response,
    });

    await expect(deleteAdapterArtifact('project', 'adapter-1')).rejects.toThrow(
      'deployment-1',
    );
  });
});

describe('createAdapterArtifact', () => {
  it('creates an adapter and returns its upload URLs', async () => {
    mockPOST.mockResolvedValue(
      okData({
        ...artifact,
        uploads: [
          {
            path: 'adapter_config.json',
            method: 'PUT',
            url: 'https://storage/adapter_config.json',
            expiresAt: '2099-01-01T00:00:00Z',
          },
        ],
      }),
    );
    const request = {
      type: 'adapter' as const,
      source: { type: 'upload' as const },
      modelId: 'example-org/my-adapter',
      compatibleWith: ['example-org/example-model'],
      files: ['adapter_config.json'],
    };

    const result = await createAdapterArtifact('project', request);

    expect(mockPOST).toHaveBeenCalledWith('/api/projects/{project}/artifacts', {
      params: { path: { project: 'project' } },
      body: request,
    });
    expect(result.uploads).toHaveLength(1);
  });

  it('throws when adapter creation fails', async () => {
    mockPOST.mockResolvedValue({
      data: undefined,
      error: { detail: 'Validation failed' },
      response: { status: 400, statusText: 'Bad Request' } as Response,
    });

    await expect(
      createAdapterArtifact('project', {
        type: 'adapter',
        source: { type: 'upload' },
        modelId: 'example-org/my-adapter',
        compatibleWith: ['example-org/example-model'],
      }),
    ).rejects.toThrow('Failed to create adapter: Validation failed');
  });
});

describe('startMultipartUpload', () => {
  it('starts a multipart upload for one file', async () => {
    mockPOST.mockResolvedValue(okData({ uploadId: 'upload-1' }));

    const result = await startMultipartUpload('project', 'adapter-1', {
      path: 'adapter_model.safetensors',
    });

    expect(mockPOST).toHaveBeenCalledWith(
      '/api/projects/{project}/artifacts/{name}/multipart',
      {
        params: { path: { project: 'project', name: 'adapter-1' } },
        body: { path: 'adapter_model.safetensors' },
      },
    );
    expect(result).toEqual({ uploadId: 'upload-1' });
  });

  it('throws when starting the upload fails', async () => {
    mockPOST.mockResolvedValue({
      data: undefined,
      error: { detail: 'No storage prefix' },
      response: { status: 400, statusText: 'Bad Request' } as Response,
    });

    await expect(
      startMultipartUpload('project', 'adapter-1', {
        path: 'adapter_model.safetensors',
      }),
    ).rejects.toThrow('Failed to start multipart upload: No storage prefix');
  });
});

describe('signMultipartParts', () => {
  it('signs a batch of part numbers', async () => {
    mockPOST.mockResolvedValue(
      okData({
        parts: [
          {
            partNumber: 1,
            method: 'PUT',
            url: 'https://storage/part-1',
            expiresAt: '2099-01-01T00:00:00Z',
          },
        ],
      }),
    );

    const result = await signMultipartParts('project', 'adapter-1', {
      path: 'adapter_model.safetensors',
      uploadId: 'upload-1',
      partNumbers: [1],
    });

    expect(mockPOST).toHaveBeenCalledWith(
      '/api/projects/{project}/artifacts/{name}/multipart/parts',
      {
        params: { path: { project: 'project', name: 'adapter-1' } },
        body: {
          path: 'adapter_model.safetensors',
          uploadId: 'upload-1',
          partNumbers: [1],
        },
      },
    );
    expect(result.parts).toHaveLength(1);
  });

  it('throws when signing fails', async () => {
    mockPOST.mockResolvedValue({
      data: undefined,
      error: { detail: 'Endpoint unreachable' },
      response: { status: 503, statusText: 'Service Unavailable' } as Response,
    });

    await expect(
      signMultipartParts('project', 'adapter-1', {
        path: 'adapter_model.safetensors',
        uploadId: 'upload-1',
        partNumbers: [1],
      }),
    ).rejects.toThrow('Failed to sign multipart parts: Endpoint unreachable');
  });
});

describe('completeMultipartUpload', () => {
  it('completes a multipart upload', async () => {
    mockPOST.mockResolvedValue({
      error: undefined,
      response: { ok: true, status: 204 } as Response,
    });

    await completeMultipartUpload('project', 'adapter-1', {
      path: 'adapter_model.safetensors',
      uploadId: 'upload-1',
      parts: [{ number: 1, etag: '"abc"' }],
    });

    expect(mockPOST).toHaveBeenCalledWith(
      '/api/projects/{project}/artifacts/{name}/multipart/complete',
      {
        params: { path: { project: 'project', name: 'adapter-1' } },
        body: {
          path: 'adapter_model.safetensors',
          uploadId: 'upload-1',
          parts: [{ number: 1, etag: '"abc"' }],
        },
      },
    );
  });

  it('throws when completion fails', async () => {
    mockPOST.mockResolvedValue({
      error: { detail: 'uploadId unknown' },
      response: { ok: false, status: 404 } as Response,
    });

    await expect(
      completeMultipartUpload('project', 'adapter-1', {
        path: 'adapter_model.safetensors',
        uploadId: 'upload-1',
        parts: [],
      }),
    ).rejects.toThrow('Failed to complete multipart upload: uploadId unknown');
  });
});

describe('cancellable requests', () => {
  it.each([
    [
      'getAdapterArtifact',
      mockGET,
      okData(artifact),
      (signal: AbortSignal) =>
        getAdapterArtifact('project', 'adapter-1', { signal }),
    ],
    [
      'startMultipartUpload',
      mockPOST,
      okData({ uploadId: 'upload-1' }),
      (signal: AbortSignal) =>
        startMultipartUpload(
          'project',
          'adapter-1',
          { path: 'a.bin' },
          { signal },
        ),
    ],
    [
      'signMultipartParts',
      mockPOST,
      okData({ parts: [] }),
      (signal: AbortSignal) =>
        signMultipartParts(
          'project',
          'adapter-1',
          { path: 'a.bin', uploadId: 'upload-1', partNumbers: [1] },
          { signal },
        ),
    ],
    [
      'completeMultipartUpload',
      mockPOST,
      { error: undefined, response: { ok: true, status: 204 } as Response },
      (signal: AbortSignal) =>
        completeMultipartUpload(
          'project',
          'adapter-1',
          { path: 'a.bin', uploadId: 'upload-1', parts: [] },
          { signal },
        ),
    ],
  ])(
    '%s hands the caller signal to the request',
    async (_name, mock, result, call) => {
      mock.mockResolvedValue(result);
      const { signal } = new AbortController();

      await call(signal);

      expect(mock.mock.calls[0][1].signal).toBe(signal);
    },
  );
});

describe('waitForAdapterArtifactRemoval', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('resolves once the deleted artifact starts returning not found', async () => {
    mockGET.mockResolvedValueOnce(okData(artifact)).mockResolvedValueOnce({
      data: undefined,
      error: { detail: 'Adapter not found' },
      response: { status: 404, statusText: 'Not Found' } as Response,
    });

    const removal = waitForAdapterArtifactRemoval('project', 'adapter-1');
    const assertion = expect(removal).resolves.toBeUndefined();
    await vi.runAllTimersAsync();
    await assertion;

    expect(mockGET).toHaveBeenCalledTimes(2);
  });

  it('gives up without throwing once polling attempts are exhausted', async () => {
    mockGET.mockResolvedValue(okData(artifact));

    const removal = waitForAdapterArtifactRemoval('project', 'adapter-1');
    const assertion = expect(removal).resolves.toBeUndefined();
    await vi.runAllTimersAsync();
    await assertion;
  });

  it('propagates a failure unrelated to the artifact having been removed', async () => {
    mockGET.mockResolvedValue({
      data: undefined,
      error: { detail: 'Service unavailable' },
      response: { status: 503, statusText: 'Service Unavailable' } as Response,
    });

    const removal = waitForAdapterArtifactRemoval('project', 'adapter-1');
    const assertion = expect(removal).rejects.toThrow('Service unavailable');
    await vi.runAllTimersAsync();
    await assertion;
  });
});

describe('adapter export', () => {
  const exportUrl = '/api/projects/my-project/artifacts/my-adapter/export';
  /** An archive stream that records whether anyone read from it or cancelled it. */
  const archiveStream = () => {
    const state = { pulls: 0, cancelled: false };
    const body = new ReadableStream<Uint8Array>(
      {
        pull(controller) {
          state.pulls += 1;
          controller.enqueue(new Uint8Array(8));
        },
        cancel() {
          state.cancelled = true;
        },
      },
      { highWaterMark: 0 },
    );
    return { state, response: new Response(body, { status: 200 }) };
  };
  const spyOnLink = () =>
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  // The API's real error envelope: the reason is under `detail`, beside `additional_info`.
  const refusal = (status: number, message: string, headers?: HeadersInit) =>
    Response.json(
      { detail: message, additional_info: 'Not shown to the user.' },
      { status, headers },
    );
  const failureOf = (response: Response) => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(response);
    return exportAdapterArtifact('my-project', 'my-adapter').catch(
      (error: unknown) => error,
    );
  };

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('keeps an unusual name inside its own path segment', async () => {
    const click = spyOnLink();
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(archiveStream().response);

    await exportAdapterArtifact('my-project', 'a/b');

    const anchor = click.mock.contexts[0] as HTMLAnchorElement;
    const expectedPath = '/api/projects/my-project/artifacts/a%2Fb/export';
    expect(anchor.getAttribute('href')).toBe(expectedPath);
    expect(fetchSpy.mock.calls[0][0]).toBe(expectedPath);
  });

  it('probes first, then hands the export to the browser as a download link', async () => {
    const click = spyOnLink();
    const archive = archiveStream();
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(archive.response);

    await exportAdapterArtifact('my-project', 'my-adapter');

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(fetchSpy.mock.calls[0][0]).toBe(exportUrl);
    expect(click).toHaveBeenCalledTimes(1);
    const anchor = click.mock.contexts[0] as HTMLAnchorElement;
    expect(anchor.getAttribute('href')).toBe(exportUrl);
    expect(anchor.hasAttribute('download')).toBe(true);
    // The temporary link must not linger in the page.
    expect(document.body.contains(anchor)).toBe(false);
  });

  it('never downloads the archive during the probe and releases the connection', async () => {
    spyOnLink();
    const archive = archiveStream();
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValue(archive.response);

    await exportAdapterArtifact('my-project', 'my-adapter');

    const { signal } = fetchSpy.mock.calls[0][1] as RequestInit;
    expect(archive.state.pulls).toBe(0);
    expect(archive.state.cancelled).toBe(true);
    expect(signal?.aborted).toBe(true);
  });

  it('does not report its own cancellation as a failure', async () => {
    const click = spyOnLink();
    const response = new Response(null, { status: 200 });
    Object.defineProperty(response, 'body', {
      value: {
        cancel: () => Promise.reject(new DOMException('aborted', 'AbortError')),
      },
    });
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(response);

    await expect(
      exportAdapterArtifact('my-project', 'my-adapter'),
    ).resolves.toBeUndefined();
    expect(click).toHaveBeenCalledTimes(1);
  });

  it.each([
    [404, 'Artifact not found'],
    [409, 'Artifact is not ready'],
    [
      409,
      "Artifact 'my-adapter' is too large to export: its files hold 12000 MB and an export carries at most 10240 MB. Fetch its files with /download instead.",
    ],
    [401, 'Not authenticated'],
  ])(
    'refuses a %i without a link and carries the status',
    async (status, message) => {
      const click = spyOnLink();
      vi.spyOn(globalThis, 'fetch').mockResolvedValue(refusal(status, message));

      const failure = await exportAdapterArtifact(
        'my-project',
        'my-adapter',
      ).catch((error: unknown) => error);

      expect(failure).toBeInstanceOf(APIRequestError);
      expect(failure).toMatchObject({ message, statusCode: status });
      expect(click).not.toHaveBeenCalled();
    },
  );

  it('names the adapter the way the API refuses it', async () => {
    spyOnLink();
    const message = "Artifact 'my-adapter' not found in namespace 'my-project'";

    const failure = await failureOf(refusal(404, message));

    expect(failure).toMatchObject({ message, statusCode: 404 });
  });

  it.each([
    ['an `error` field', { error: 'From error' }, 'From error'],
    ['a `message` field', { message: 'From message' }, 'From message'],
    [
      'a nested error message',
      { error: { message: 'From nested' } },
      'From nested',
    ],
  ])('also reads a refusal carried in %s', async (_label, body, message) => {
    spyOnLink();

    const failure = await failureOf(Response.json(body, { status: 409 }));

    expect(failure).toMatchObject({ message, statusCode: 409 });
  });

  it.each([
    [
      'a plain-text body',
      () =>
        new Response('upstream connect error', {
          status: 503,
          statusText: 'Service Unavailable',
        }),
      'upstream connect error',
    ],
    [
      'a gateway error page',
      () =>
        new Response('<html><body>502 Bad Gateway</body></html>', {
          status: 502,
          statusText: 'Bad Gateway',
          headers: { 'Content-Type': 'text/html' },
        }),
      'Bad Gateway',
    ],
    [
      'an empty body',
      () => new Response('', { status: 409, statusText: 'Conflict' }),
      'Conflict',
    ],
    [
      'a JSON body with no reason',
      () => Response.json({ foo: 1 }, { status: 409, statusText: 'Conflict' }),
      'Conflict',
    ],
  ])(
    'keeps what a refusal can still say for %s',
    async (_label, makeResponse, message) => {
      const click = spyOnLink();

      const failure = await failureOf(makeResponse());

      expect(failure).toBeInstanceOf(APIRequestError);
      expect(failure).toMatchObject({ message });
      expect(click).not.toHaveBeenCalled();
    },
  );

  it.each([
    ['no body', () => new Response('', { status: 429 })],
    ['a JSON body with no reason', () => Response.json({}, { status: 429 })],
    [
      'a gateway page',
      () =>
        new Response('<html></html>', {
          status: 429,
          headers: { 'Content-Type': 'text/html' },
        }),
    ],
  ])(
    'leaves the message empty when %s and no status text come back',
    async (_label, makeResponse) => {
      // Behind HTTP/2 the status text is empty, and the hook replaces an empty message with its own text.
      spyOnLink();

      const failure = await failureOf(makeResponse());

      expect(failure).toMatchObject({ message: '', statusCode: 429 });
    },
  );

  it('tells a busy refusal how long to wait', async () => {
    const click = spyOnLink();
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      refusal(429, 'Too many exports', { 'Retry-After': '30' }),
    );

    const failure = await exportAdapterArtifact(
      'my-project',
      'my-adapter',
    ).catch((error: unknown) => error);

    expect(failure).toBeInstanceOf(APIRequestError);
    expect(failure).toMatchObject({
      message: 'Too many exports',
      statusCode: 429,
      retryAfterSeconds: 30,
    });
    expect(click).not.toHaveBeenCalled();
  });

  it.each([
    ['missing', undefined],
    ['non-numeric', 'soon'],
    ['an HTTP date', 'Wed, 21 Oct 2026 07:28:00 GMT'],
    ['zero', '0'],
  ])(
    'gives no wait hint when Retry-After is %s',
    async (_label, retryAfter) => {
      vi.spyOn(globalThis, 'fetch').mockResolvedValue(
        refusal(
          429,
          'Too many exports',
          retryAfter === undefined ? undefined : { 'Retry-After': retryAfter },
        ),
      );

      const failure = await exportAdapterArtifact(
        'my-project',
        'my-adapter',
      ).catch((error: unknown) => error);

      expect(failure).toMatchObject({ statusCode: 429 });
      expect(failure).toHaveProperty('retryAfterSeconds', undefined);
    },
  );

  it('rejects normally, without a link, when the network fails', async () => {
    const click = spyOnLink();
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(
      new TypeError('Failed to fetch'),
    );

    await expect(
      exportAdapterArtifact('my-project', 'my-adapter'),
    ).rejects.toThrow('Failed to fetch');
    expect(click).not.toHaveBeenCalled();
  });
});
