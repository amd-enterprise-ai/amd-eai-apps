// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, render, screen } from '@testing-library/react';
import { getServerSession } from 'next-auth';
import { serverSideTranslations } from 'next-i18next/serverSideTranslations';

import {
  fetchClusterWorkloadsMetrics,
  fetchClusterWorkloadsStatusStats,
} from '@/services/app';
import {
  getCluster as getServerCluster,
  getClusterWorkloadsStatusStats as getServerClusterWorkloadsStatusStats,
} from '@/services/server';

import { Cluster } from '@/types/clusters';
import { ClusterStatus } from '@/types/enums/cluster-status';
import { WorkloadStatusStatsResponse } from '@/types/metrics';

import ClusterWorkloadsPage, {
  getServerSideProps,
} from '@/pages/clusters/[id]/workloads';

import wrapper from '@/__tests__/ProviderWrapper';
import '@testing-library/jest-dom';
import { Mock } from 'vitest';

const cluster: Cluster = {
  id: '1',
  name: 'test-cluster',
  lastHeartbeatAt: '2025-03-11T23:24:03.733668Z',
  availableResources: {
    cpuMilliCores: 16000,
    memoryBytes: 322122547200,
    ephemeralStorageBytes: 32212254720,
    gpuCount: 8,
  },
  allocatedResources: {
    cpuMilliCores: 6500,
    memoryBytes: 32212254720,
    ephemeralStorageBytes: 21474836480,
    gpuCount: 6,
  },
  totalNodeCount: 2,
  availableNodeCount: 2,
  assignedQuotaCount: 1,
  gpuInfo: {
    vendor: 'AMD',
    type: '740c',
    name: 'Instinct MI250X',
    memoryBytesPerDevice: 68719476736,
  },
  status: ClusterStatus.HEALTHY,
  createdAt: '2025-03-11T23:14:03.733668Z',
  gpuAllocationPercentage: 75.0,
  cpuAllocationPercentage: 40.625,
  memoryAllocationPercentage: 10.0,
};

const mockWorkloadsStatusStats: WorkloadStatusStatsResponse = {
  name: 'test-cluster',
  totalWorkloads: 15,
  statusCounts: [
    { status: 'Running' as any, count: 5 },
    { status: 'Pending' as any, count: 3 },
    { status: 'Complete' as any, count: 7 },
  ],
};

vi.mock('@/services/app', async (importOriginal) => {
  return {
    ...(await importOriginal()),
    fetchClusterWorkloadsMetrics: vi.fn(),
    fetchClusterWorkloadsStatusStats: vi.fn(),
  };
});

vi.mock('next-auth', () => ({
  getServerSession: vi.fn(),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: vi.fn(),
}));

vi.mock('@/services/server', () => ({
  getCluster: vi.fn(),
  getClusterWorkloadsStatusStats: vi.fn(),
}));

const mockPush = vi.fn();
let lastStatsCardProps:
  | {
      totalWorkloads?: number;
      data?: unknown;
    }
  | undefined;

vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: '1' },
    push: mockPush,
  }),
}));

vi.mock('@/components/features/clusters', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/components/features/clusters')>();
  return {
    ...actual,
    ClusterWorkloadsStatsCard: (props: {
      totalWorkloads?: number;
      data?: unknown;
    }) => {
      lastStatsCardProps = props;
      return <div data-testid="cluster-workloads-stats" />;
    },
  };
});

describe('cluster workloads page', () => {
  beforeEach(() => {
    vi.mocked(getServerSession).mockResolvedValue({
      accessToken: 'token-789',
    } as any);
    vi.mocked(serverSideTranslations).mockResolvedValue({
      _nextI18Next: {
        initialI18nStore: {
          en: {
            clusters: {
              title: 'Clusters',
              workloads: { title: 'Workloads' },
            },
          },
        },
      },
      i18n: true,
    } as any);
    vi.mocked(getServerCluster).mockResolvedValue(cluster as any);
    vi.mocked(getServerClusterWorkloadsStatusStats).mockResolvedValue(
      mockWorkloadsStatusStats as any,
    );
    lastStatsCardProps = undefined;
  });

  const renderClusterWorkloadsPage = (
    props?: Partial<React.ComponentProps<typeof ClusterWorkloadsPage>>,
  ) => {
    return render(
      <ClusterWorkloadsPage
        cluster={cluster}
        workloadsStatusStats={mockWorkloadsStatusStats}
        {...props}
      />,
      { wrapper },
    );
  };

  it('should not crash the page', () => {
    const { container } = renderClusterWorkloadsPage();
    expect(container).toBeTruthy();
  });

  it('should render cluster name in header', () => {
    renderClusterWorkloadsPage();
    expect(screen.getAllByText('test-cluster').length).toBeGreaterThan(0);
  });

  it('should render workloads title', () => {
    renderClusterWorkloadsPage();
    expect(screen.getByText('workloads.title')).toBeInTheDocument();
  });

  it('should call fetchClusterWorkloadsStatusStats', () => {
    act(() => {
      renderClusterWorkloadsPage();
    });

    expect(fetchClusterWorkloadsStatusStats as Mock).toHaveBeenCalledWith('1');
  });

  it('should call fetchClusterWorkloadsMetrics', () => {
    act(() => {
      renderClusterWorkloadsPage();
    });

    expect(fetchClusterWorkloadsMetrics as Mock).toHaveBeenCalled();
  });

  it('should have back button that navigates to cluster page', () => {
    renderClusterWorkloadsPage();

    const backButton = screen.getByLabelText('workloads.actions.back');
    expect(backButton).toBeInTheDocument();
  });

  it('should navigate back to cluster page when back button is clicked', async () => {
    await act(() => {
      renderClusterWorkloadsPage();
    });

    const backButton = screen.getByLabelText('workloads.actions.back');
    await act(() => {
      backButton.click();
    });

    expect(mockPush).toHaveBeenCalledWith('/clusters/1');
  });

  it('uses zero total and empty status counts when workloads status data is missing', () => {
    renderClusterWorkloadsPage({
      workloadsStatusStats: undefined as any,
    });
    expect(lastStatsCardProps?.totalWorkloads).toBe(0);
    expect(lastStatsCardProps?.data).toEqual([]);
  });

  describe('getServerSideProps', () => {
    it('returns cluster, stats and breadcrumb on success', async () => {
      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: '1' },
      } as any);

      expect(getServerSession).toHaveBeenCalled();
      expect(getServerCluster).toHaveBeenCalledWith('1', 'token-789');
      expect(getServerClusterWorkloadsStatusStats).toHaveBeenCalledWith(
        '1',
        'token-789',
      );
      expect(serverSideTranslations).toHaveBeenCalledWith('en', [
        'common',
        'sharedComponents',
        'clusters',
        'workloads',
      ]);
      expect(result).toEqual({
        props: {
          _nextI18Next: {
            initialI18nStore: {
              en: {
                clusters: {
                  title: 'Clusters',
                  workloads: { title: 'Workloads' },
                },
              },
            },
          },
          i18n: true,
          cluster,
          workloadsStatusStats: mockWorkloadsStatusStats,
          pageBreadcrumb: [
            { title: 'Clusters', href: '/clusters' },
            { title: 'test-cluster', href: '/clusters/1' },
            { title: 'Workloads' },
          ],
        },
      });
    });

    it('redirects to dashboard when server requests fail', async () => {
      vi.mocked(getServerCluster).mockRejectedValue(
        new Error('cluster missing'),
      );

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: '1' },
      } as any);

      expect(result).toEqual({
        redirect: {
          destination: '/',
          permanent: false,
        },
      });
    });
  });
});
