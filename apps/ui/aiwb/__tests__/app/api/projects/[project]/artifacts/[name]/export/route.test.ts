// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { NextRequest } from 'next/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  GET,
  maxDuration,
} from '@/app/api/projects/[project]/artifacts/[name]/export/route';

const mockAuthenticateRoute = vi.fn();
const mockFetch = vi.fn();

vi.mock('@amdenterpriseai/utils/server', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/server')>();
  return {
    ...actual,
    authenticateRoute: (...args: unknown[]) => mockAuthenticateRoute(...args),
  };
});

const API_SERVICE_URL = 'https://api.example.com';
const ACCESS_TOKEN = 'mock-access-token';

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubEnv('AIRM_API_SERVICE_URL', API_SERVICE_URL);
  vi.stubGlobal('fetch', mockFetch);
  mockAuthenticateRoute.mockResolvedValue({ accessToken: ACCESS_TOKEN });
});

describe('/api/projects/{project}/artifacts/{name}/export', () => {
  it('streams the adapter archive from the backend export', async () => {
    mockFetch.mockResolvedValue(
      new Response('zip-bytes', {
        headers: { 'Content-Type': 'application/zip' },
      }),
    );
    const request = new NextRequest(
      'http://localhost:3000/api/projects/my-project/artifacts/my-adapter/export',
    );

    const response = await GET(request);

    expect(mockFetch).toHaveBeenCalledWith(
      `${API_SERVICE_URL}/v1/projects/my-project/artifacts/my-adapter/export`,
      expect.objectContaining({ method: 'GET' }),
    );
    expect(response.headers.get('Content-Type')).toBe('application/zip');
  });

  it('lets a large export run for as long as the long-lived download route', () => {
    expect(maxDuration).toBe(3600);
  });
});
