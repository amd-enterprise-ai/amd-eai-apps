// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';

import { WorkloadStatus } from '@/types/enums/workloads';

import { ClusterWorkloadsStatsCard } from '@/components/features/clusters';

import wrapper from '@/__tests__/ProviderWrapper';

const mockData = [
  { status: WorkloadStatus.RUNNING, count: 5 },
  { status: WorkloadStatus.PENDING, count: 3 },
  { status: WorkloadStatus.COMPLETE, count: 10 },
  { status: WorkloadStatus.FAILED, count: 2 },
];

let lastSplitCardProps:
  | {
      isLoading?: boolean;
      data?: { values?: unknown[] } | null;
    }
  | undefined;

vi.mock('@amdenterpriseai/components', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/components')>();
  return {
    ...actual,
    CategorySplitStatsCard: (props: {
      title: ReactNode;
      total: ReactNode;
      isLoading?: boolean;
      data?: { values?: unknown[] } | null;
    }) => {
      lastSplitCardProps = props;
      return (
        <div>
          <div>{props.title}</div>
          <div>{props.total}</div>
          <span>{props.isLoading ? 'stats-loading' : 'stats-ready'}</span>
          <span>{props.data ? 'stats-has-data' : 'stats-no-data'}</span>
        </div>
      );
    },
  };
});

describe('ClusterWorkloadsStatsCard', () => {
  beforeEach(() => {
    lastSplitCardProps = undefined;
  });

  it('renders cluster name', () => {
    render(
      <ClusterWorkloadsStatsCard
        clusterName="Test Cluster"
        totalWorkloads={20}
        data={mockData}
        isLoading={false}
      />,
      { wrapper },
    );
    expect(screen.getByText('Test Cluster')).toBeInTheDocument();
  });

  it('renders total workloads count', () => {
    render(
      <ClusterWorkloadsStatsCard
        clusterName="Test Cluster"
        totalWorkloads={20}
        data={mockData}
        isLoading={false}
      />,
      { wrapper },
    );
    expect(screen.getByText('20')).toBeInTheDocument();
    expect(screen.getByText('stats-has-data')).toBeInTheDocument();
  });

  it('passes loading state through to the stats card', () => {
    render(
      <ClusterWorkloadsStatsCard
        clusterName="Test Cluster"
        totalWorkloads={20}
        data={mockData}
        isLoading={true}
      />,
      { wrapper },
    );
    expect(screen.getByText('stats-loading')).toBeInTheDocument();
    expect(lastSplitCardProps?.isLoading).toBe(true);
  });

  it('renders with empty data', () => {
    render(
      <ClusterWorkloadsStatsCard
        clusterName="Test Cluster"
        totalWorkloads={0}
        data={[]}
        isLoading={false}
      />,
      { wrapper },
    );
    expect(screen.getByText('Test Cluster')).toBeInTheDocument();
    expect(screen.getByText('0')).toBeInTheDocument();
    expect(screen.getByText('stats-has-data')).toBeInTheDocument();
    expect(lastSplitCardProps?.data?.values).toEqual([]);
  });

  it('passes null chart data when data prop is null', () => {
    render(
      <ClusterWorkloadsStatsCard
        clusterName="Test Cluster"
        totalWorkloads={0}
        data={null as any}
        isLoading={false}
      />,
      { wrapper },
    );
    expect(screen.getByText('Test Cluster')).toBeInTheDocument();
    expect(screen.getByText('stats-no-data')).toBeInTheDocument();
    expect(lastSplitCardProps?.data).toBeNull();
  });
});
