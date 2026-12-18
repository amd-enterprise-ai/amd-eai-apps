// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { NextRequest } from 'next/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  GET,
  maxDuration,
} from '@/app/api/projects/[project]/datasets/[id]/download/route';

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

describe('/api/projects/{project}/datasets/{id}/download', () => {
  it('streams the dataset from the backend download', async () => {
    mockFetch.mockResolvedValue(
      new Response('rows', {
        headers: {
          'Content-Type': 'application/jsonl',
          'Content-Disposition': 'attachment; filename="chats.jsonl"',
        },
      }),
    );
    const request = new NextRequest(
      'http://localhost:3000/api/projects/my-project/datasets/dataset-1/download',
    );

    const response = await GET(request);

    expect(mockFetch).toHaveBeenCalledWith(
      `${API_SERVICE_URL}/v1/projects/my-project/datasets/dataset-1/download`,
      expect.objectContaining({ method: 'GET' }),
    );
    expect(response.headers.get('Content-Type')).toBe('application/jsonl');
    expect(response.headers.get('Content-Disposition')).toBe(
      'attachment; filename="chats.jsonl"',
    );
    expect(await response.text()).toBe('rows');
  });

  it("forwards the backend's Cache-Control so a cache does not keep the dataset", async () => {
    mockFetch.mockResolvedValue(
      new Response('rows', { headers: { 'Cache-Control': 'no-store' } }),
    );
    const request = new NextRequest(
      'http://localhost:3000/api/projects/my-project/datasets/dataset-1/download',
    );

    const response = await GET(request);

    expect(response.headers.get('Cache-Control')).toBe('no-store');
  });

  it('keeps allowing a large dataset to download for as long as it takes', () => {
    expect(maxDuration).toBe(3600);
  });
});
