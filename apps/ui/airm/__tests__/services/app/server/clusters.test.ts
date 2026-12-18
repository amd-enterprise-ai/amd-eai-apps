// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  getCluster,
  getClusterNode,
  getClusterNodes,
  getClusterProjects,
  getClusters,
  getClusterStats,
  getClusterWorkloadsStatusStats,
} from '@/services/server';

import { getErrorMessage } from '@amdenterpriseai/utils/app';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/app')>();
  return {
    ...actual,
    getErrorMessage: vi.fn(async () => 'error message'),
  };
});

const OLD_ENV = process.env;

describe('clusters server service', () => {
  beforeEach(() => {
    vi.resetModules();
    global.fetch = vi.fn();
    process.env = { ...OLD_ENV, AIRM_API_SERVICE_URL: 'http://test-api' };
  });

  afterEach(() => {
    vi.clearAllMocks();
    process.env = OLD_ENV;
  });

  describe('getClusterWorkloadsStatusStats', () => {
    it('returns workload status stats on success', async () => {
      const mockJson = {
        name: 'Test Cluster',
        totalWorkloads: 15,
        statusCounts: [
          { status: 'Running', count: 5 },
          { status: 'Pending', count: 3 },
          { status: 'Complete', count: 7 },
        ],
      };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });
      const result = await getClusterWorkloadsStatusStats(
        'cluster-123',
        'token',
      );
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters/cluster-123/workloads/stats',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
      expect(result).toEqual(mockJson);
    });

    it('throws error on failure', async () => {
      (global.fetch as any).mockResolvedValue({
        ok: false,
        json: vi.fn(),
      });
      await expect(
        getClusterWorkloadsStatusStats('cluster-123', 'token'),
      ).rejects.toThrow(
        'Failed to get cluster workload status stats: error message',
      );
      expect(getErrorMessage).toHaveBeenCalled();
    });
  });

  describe('getClusters', () => {
    it('returns clusters on success', async () => {
      const mockJson = { data: [] };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });

      await expect(getClusters('token')).resolves.toEqual(mockJson);
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
    });

    it('throws error when request fails', async () => {
      (global.fetch as any).mockResolvedValue({ ok: false, json: vi.fn() });
      await expect(getClusters('token')).rejects.toThrow(
        'Failed to get clusters: error message',
      );
    });
  });

  describe('getCluster', () => {
    it('returns cluster on success', async () => {
      const mockJson = { id: 'c1' };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });

      await expect(getCluster('c1', 'token')).resolves.toEqual(mockJson);
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters/c1',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
    });

    it('throws error when request fails', async () => {
      (global.fetch as any).mockResolvedValue({ ok: false, json: vi.fn() });
      await expect(getCluster('c1', 'token')).rejects.toThrow(
        'Failed to get cluster: error message',
      );
    });
  });

  describe('getClusterNodes', () => {
    it('returns cluster nodes on success', async () => {
      const mockJson = { data: [] };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });

      await expect(getClusterNodes('c1', 'token')).resolves.toEqual(mockJson);
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters/c1/nodes',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
    });

    it('throws error when request fails', async () => {
      (global.fetch as any).mockResolvedValue({ ok: false, json: vi.fn() });
      await expect(getClusterNodes('c1', 'token')).rejects.toThrow(
        'Failed to get cluster nodes: error message',
      );
    });
  });

  describe('getClusterNode', () => {
    it('returns cluster node on success', async () => {
      const mockJson = { id: 'n1' };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });

      await expect(getClusterNode('c1', 'n1', 'token')).resolves.toEqual(
        mockJson,
      );
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters/c1/nodes/n1',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
    });

    it('throws error when request fails', async () => {
      (global.fetch as any).mockResolvedValue({ ok: false, json: vi.fn() });
      await expect(getClusterNode('c1', 'n1', 'token')).rejects.toThrow(
        'Failed to get cluster node: error message',
      );
    });
  });

  describe('getClusterProjects', () => {
    it('returns cluster projects on success', async () => {
      const mockJson = { data: [] };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });

      await expect(getClusterProjects('c1', 'token')).resolves.toEqual(
        mockJson,
      );
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters/c1/projects',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
    });

    it('throws error when request fails', async () => {
      (global.fetch as any).mockResolvedValue({ ok: false, json: vi.fn() });
      await expect(getClusterProjects('c1', 'token')).rejects.toThrow(
        'Failed to get cluster quota: error message',
      );
    });
  });

  describe('getClusterStats', () => {
    it('returns cluster stats on success', async () => {
      const mockJson = { totalClusters: 2 };
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: vi.fn().mockResolvedValue(mockJson),
      });

      await expect(getClusterStats('token')).resolves.toEqual(mockJson);
      expect(global.fetch).toHaveBeenCalledWith(
        'http://test-api/v1/clusters/stats',
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: 'Bearer token',
          }),
        }),
      );
    });

    it('throws error when request fails', async () => {
      (global.fetch as any).mockResolvedValue({ ok: false, json: vi.fn() });
      await expect(getClusterStats('token')).rejects.toThrow(
        'Failed to get cluster: error message',
      );
    });
  });
});
