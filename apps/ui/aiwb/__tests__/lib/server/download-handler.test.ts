// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { NextRequest } from 'next/server';

import { GET, maxDuration } from '@/lib/server/download-handler';

const mockAuthenticateRoute = vi.fn();
const mockHandleError = vi.fn();
const mockFetch = vi.fn();

vi.mock('@amdenterpriseai/utils/server', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/server')>();
  return {
    ...actual,
    authenticateRoute: (...args: unknown[]) => mockAuthenticateRoute(...args),
    handleError: (...args: unknown[]) => mockHandleError(...args),
  };
});

const MOCK_API_SERVICE_URL = 'https://api.example.com';
const MOCK_ACCESS_TOKEN = 'mock-access-token';
const EXPORT_PATH = '/api/projects/demo/artifacts/my-lora/export';

function createNextRequest(path: string): NextRequest {
  return new NextRequest(new URL(path, 'http://localhost:3000'));
}

beforeEach(() => {
  vi.stubEnv('AIRM_API_SERVICE_URL', MOCK_API_SERVICE_URL);
  vi.stubGlobal('fetch', mockFetch);
  mockAuthenticateRoute.mockResolvedValue({ accessToken: MOCK_ACCESS_TOKEN });
  mockHandleError.mockImplementation((error: { status?: number }) =>
    Response.json({ error: 'failed' }, { status: error.status ?? 500 }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe('download-handler', () => {
  it('allows a download to run as long as a large export needs', () => {
    expect(maxDuration).toBe(3600);
  });

  it('fetches the mirrored backend path with the caller token', async () => {
    mockFetch.mockResolvedValue(new Response('zip-bytes', { status: 200 }));

    await GET(createNextRequest(EXPORT_PATH));

    expect(mockFetch).toHaveBeenCalledWith(
      `${MOCK_API_SERVICE_URL}/v1/projects/demo/artifacts/my-lora/export`,
      expect.objectContaining({
        method: 'GET',
        headers: { Authorization: `Bearer ${MOCK_ACCESS_TOKEN}` },
      }),
    );
  });

  it('passes the archive body through with its type and file name', async () => {
    mockFetch.mockResolvedValue(
      new Response('zip-bytes', {
        status: 200,
        headers: {
          'Content-Type': 'application/zip',
          'Content-Disposition': 'attachment; filename="my-lora.zip"',
          'Cache-Control': 'no-store',
        },
      }),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(response.status).toBe(200);
    expect(response.headers.get('Content-Type')).toBe('application/zip');
    expect(response.headers.get('Content-Disposition')).toBe(
      'attachment; filename="my-lora.zip"',
    );
    expect(response.headers.get('Cache-Control')).toBe('no-store');
    expect(await response.text()).toBe('zip-bytes');
  });

  it('does not invent Cache-Control when the backend sends none', async () => {
    mockFetch.mockResolvedValue(
      new Response('zip-bytes', {
        status: 200,
        headers: { 'Content-Type': 'application/zip' },
      }),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(response.headers.get('Cache-Control')).toBeNull();
  });

  it('does not pass through backend headers outside the allowlist', async () => {
    mockFetch.mockResolvedValue(
      new Response('zip-bytes', {
        status: 200,
        headers: {
          'Content-Type': 'application/zip',
          'X-Internal-Trace': 'abc',
          'Set-Cookie': 'session=1',
        },
      }),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(response.headers.get('X-Internal-Trace')).toBeNull();
    expect(response.headers.get('Set-Cookie')).toBeNull();
  });

  it('relays a backend refusal with its status instead of an archive', async () => {
    mockFetch.mockResolvedValue(
      Response.json({ detail: 'incomplete adapter' }, { status: 409 }),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(response.status).toBe(409);
    expect(await response.json()).toEqual({ detail: 'incomplete adapter' });
  });

  it('keeps Retry-After on a throttled backend response', async () => {
    mockFetch.mockResolvedValue(
      Response.json(
        { detail: 'slow down' },
        { status: 429, headers: { 'Retry-After': '30' } },
      ),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(response.status).toBe(429);
    expect(response.headers.get('Retry-After')).toBe('30');
  });

  it('keeps only the allowlisted headers of a refusal', async () => {
    mockFetch.mockResolvedValue(
      Response.json(
        { detail: 'slow down' },
        {
          status: 429,
          headers: {
            'Retry-After': '30',
            'Cache-Control': 'no-store',
            'Set-Cookie': 'session=1',
            'Content-Length': '9999',
            'Content-Encoding': 'gzip',
            'Transfer-Encoding': 'chunked',
            Connection: 'keep-alive',
            'X-Internal-Trace': 'abc',
          },
        },
      ),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(response.status).toBe(429);
    expect(response.headers.get('Content-Type')).toContain('application/json');
    expect(response.headers.get('Retry-After')).toBe('30');
    expect(response.headers.get('Cache-Control')).toBe('no-store');
    for (const name of [
      'Set-Cookie',
      'Content-Length',
      'Content-Encoding',
      'Transfer-Encoding',
      'Connection',
      'X-Internal-Trace',
    ]) {
      expect(response.headers.get(name), name).toBeNull();
    }
    expect(await response.json()).toEqual({ detail: 'slow down' });
  });

  it('stops the backend request when the browser gives up', async () => {
    mockFetch.mockResolvedValue(new Response('zip-bytes', { status: 200 }));
    const controller = new AbortController();
    const req = new NextRequest(new URL(EXPORT_PATH, 'http://localhost:3000'), {
      signal: controller.signal,
    });

    await GET(req);
    const { signal } = mockFetch.mock.calls[0][1] as { signal: AbortSignal };
    expect(signal.aborted).toBe(false);

    controller.abort();

    expect(signal.aborted).toBe(true);
  });

  it('does not call the backend when the caller cannot be authenticated', async () => {
    mockAuthenticateRoute.mockRejectedValue(
      Object.assign(new Error('unauthorized'), { status: 401 }),
    );

    const response = await GET(createNextRequest(EXPORT_PATH));

    expect(mockFetch).not.toHaveBeenCalled();
    expect(response.status).toBe(401);
  });
});
