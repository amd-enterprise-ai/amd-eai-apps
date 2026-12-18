// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  deleteWorkload,
  getClusterWorkloadsStats,
  getWorkload,
  getWorkloadGpuDevicesMetrics,
  getWorkloadGpuUtilization,
  getWorkloadMetrics,
  getWorkloadPowerUsage,
  getWorkloadsStats,
  getWorkloadVramUtilization,
} from '@/services/app';

import { APIRequestError } from '@amdenterpriseai/utils/app';

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/app')>();
  return {
    ...actual,
    getErrorMessage: vi.fn().mockResolvedValue('error message'),
  };
});

const mockJson = vi.fn();
const mockFetch = vi.fn();

globalThis.fetch = mockFetch as any;

beforeEach(() => {
  vi.clearAllMocks();
  mockFetch.mockReset();
  mockJson.mockReset();
});

describe('workloads app service', () => {
  it('getWorkload returns payload on success', async () => {
    const payload = { id: 'w1' };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkload('w1')).resolves.toEqual(payload);
    expect(mockFetch).toHaveBeenCalledWith('/api/workloads/w1', {
      method: 'GET',
    });
  });

  it('getWorkload returns null on 404', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 404 });

    await expect(getWorkload('missing')).resolves.toBeNull();
  });

  it('getWorkload throws APIRequestError on non-404 error', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 500 });

    await expect(getWorkload('w1')).rejects.toThrow(APIRequestError);
  });

  it('getWorkloadMetrics returns payload on success', async () => {
    const payload = { gpuDevices: [] };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkloadMetrics('w1')).resolves.toEqual(payload);
    expect(mockFetch).toHaveBeenCalledWith('/api/workloads/w1/metrics', {
      method: 'GET',
    });
  });

  it('getWorkloadMetrics returns null on 404', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 404 });

    await expect(getWorkloadMetrics('missing')).resolves.toBeNull();
  });

  it('getWorkloadMetrics throws APIRequestError on non-404 error', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 400 });

    await expect(getWorkloadMetrics('w1')).rejects.toThrow(APIRequestError);
  });

  it('deleteWorkload calls DELETE endpoint', async () => {
    mockFetch.mockResolvedValue({ ok: true });

    await deleteWorkload('w1');

    expect(mockFetch).toHaveBeenCalledWith('/api/workloads/w1', {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
    });
  });

  it('deleteWorkload throws APIRequestError on failure', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 409 });

    await expect(deleteWorkload('w1')).rejects.toThrow(APIRequestError);
  });

  it('getWorkloadGpuDevicesMetrics returns payload', async () => {
    const payload = { gpuDevices: [] };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkloadGpuDevicesMetrics('w1')).resolves.toEqual(payload);
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/workloads/w1/metrics/gpu-devices',
      { method: 'GET' },
    );
  });

  it('getWorkloadGpuDevicesMetrics throws APIRequestError on failure', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 500 });

    await expect(getWorkloadGpuDevicesMetrics('w1')).rejects.toThrow(
      APIRequestError,
    );
  });

  it('getWorkloadVramUtilization calls metric endpoint with params', async () => {
    const params = {
      start: '2024-01-01T00:00:00Z',
      end: '2024-01-01T01:00:00Z',
    };
    const payload = { gpuDevices: [] };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkloadVramUtilization('w1', params)).resolves.toEqual(
      payload,
    );
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/workloads/w1/metrics/gpu-devices/vram-utilization?start=2024-01-01T00%3A00%3A00Z&end=2024-01-01T01%3A00%3A00Z',
    );
  });

  it('getWorkloadGpuUtilization calls metric endpoint with params', async () => {
    const params = {
      start: '2024-01-01T00:00:00Z',
      end: '2024-01-01T01:00:00Z',
    };
    const payload = { gpuDevices: [] };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkloadGpuUtilization('w1', params)).resolves.toEqual(
      payload,
    );
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/workloads/w1/metrics/gpu-devices/gpu-utilization?start=2024-01-01T00%3A00%3A00Z&end=2024-01-01T01%3A00%3A00Z',
    );
  });

  it('getWorkloadPowerUsage calls metric endpoint with params', async () => {
    const params = {
      start: '2024-01-01T00:00:00Z',
      end: '2024-01-01T01:00:00Z',
    };
    const payload = { gpuDevices: [] };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkloadPowerUsage('w1', params)).resolves.toEqual(payload);
    expect(mockFetch).toHaveBeenCalledWith(
      '/api/workloads/w1/metrics/gpu-devices/power-usage?start=2024-01-01T00%3A00%3A00Z&end=2024-01-01T01%3A00%3A00Z',
    );
  });

  it('workload metric wrappers throw APIRequestError on fetch failure', async () => {
    const params = {
      start: '2024-01-01T00:00:00Z',
      end: '2024-01-01T01:00:00Z',
    };
    mockFetch.mockResolvedValue({ ok: false, status: 503 });

    await expect(getWorkloadVramUtilization('w1', params)).rejects.toThrow(
      APIRequestError,
    );
    await expect(getWorkloadGpuUtilization('w1', params)).rejects.toThrow(
      APIRequestError,
    );
    await expect(getWorkloadPowerUsage('w1', params)).rejects.toThrow(
      APIRequestError,
    );
  });

  it('getClusterWorkloadsStats returns payload', async () => {
    const payload = { statusCounts: [] };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getClusterWorkloadsStats('c1')).resolves.toEqual(payload);
    expect(mockFetch).toHaveBeenCalledWith('/api/clusters/c1/workloads/stats');
  });

  it('getClusterWorkloadsStats throws APIRequestError on failure', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 500 });

    await expect(getClusterWorkloadsStats('c1')).rejects.toThrow(
      APIRequestError,
    );
  });

  it('getWorkloadsStats returns payload', async () => {
    const payload = { total: 2, statuses: {} };
    mockFetch.mockResolvedValue({
      ok: true,
      json: mockJson.mockResolvedValue(payload),
    });

    await expect(getWorkloadsStats()).resolves.toEqual(payload);
    expect(mockFetch).toHaveBeenCalledWith('/api/workloads/stats');
  });

  it('getWorkloadsStats throws APIRequestError on failure', async () => {
    mockFetch.mockResolvedValue({ ok: false, status: 500 });

    await expect(getWorkloadsStats()).rejects.toThrow(APIRequestError);
  });
});
