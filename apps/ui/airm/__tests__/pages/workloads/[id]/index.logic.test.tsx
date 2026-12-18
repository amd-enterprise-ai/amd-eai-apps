// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { getServerSession } from 'next-auth';
import { serverSideTranslations } from 'next-i18next/serverSideTranslations';

import {
  getWorkloadMetrics,
  getWorkloadVramUtilization,
  getWorkloadGpuUtilization,
  getWorkloadPowerUsage,
  deleteWorkload,
} from '@/services/app';
import { getWorkload } from '@/services/server/workloads';
import { getClusterNodes } from '@/services/server/clusters';
import WorkloadDetailPage, { getServerSideProps } from '@/pages/workloads/[id]';

import { TimeRangePeriod, WorkloadType } from '@amdenterpriseai/types';
import { WorkloadStatus } from '@/types/enums/workloads';
import { WorkloadResponse } from '@/types/workloads';
import wrapper, { ProviderWrapper } from '@/__tests__/ProviderWrapper';
import { QueryClient } from '@tanstack/react-query';

const mockBack = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockClusterResourcesCard = vi.fn();
const mockGpuMetricsGrid = vi.fn();
const mockUseIsLoading = vi.fn();
const mockWorkloadBasicInfoCard = vi.fn();
let lastDeleteModalProps: any;

vi.mock('next-i18next', async (importOriginal) => {
  const actual = await importOriginal<typeof import('next-i18next')>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (key: string) => key,
      i18n: { language: 'en' },
    }),
  };
});

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@amdenterpriseai/hooks')>()),
  useSystemToast: () => ({
    toast: { success: mockToastSuccess, error: mockToastError },
  }),
  useIsLoading: (...args: unknown[]) => mockUseIsLoading(...args),
  useLastQueryUpdated: () => 0,
}));

vi.mock('@/services/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/services/app')>()),
  getWorkloadMetrics: vi.fn(),
  getWorkloadVramUtilization: vi.fn(),
  getWorkloadGpuUtilization: vi.fn(),
  getWorkloadPowerUsage: vi.fn(),
  deleteWorkload: vi.fn(),
}));

vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: 'workload-logic-id' },
    back: mockBack,
    push: vi.fn(),
    replace: vi.fn(),
  }),
}));

vi.mock('@amdenterpriseai/components', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/components')>();

  return {
    ...actual,
    ActionButton: ({ onPress, children, ...props }: any) => {
      const { secondary, icon, ...domProps } = props;
      return (
        <button onClick={onPress} {...domProps}>
          {icon}
          {children}
        </button>
      );
    },
    Button: ({ onPress, children, ...props }: any) => {
      const { startContent, isDisabled, ...domProps } = props;
      return (
        <button onClick={onPress} disabled={Boolean(isDisabled)} {...domProps}>
          {startContent}
          {children}
        </button>
      );
    },
    ChartTimeSelector: (props: any) => (
      <div>
        <button
          data-testid="change-range"
          onClick={() =>
            props.onTimeRangeChange(TimeRangePeriod['24H'], {
              start: new Date('2025-01-01T00:00:00.000Z'),
              end: new Date('2025-01-02T00:00:00.000Z'),
            })
          }
        >
          change-range
        </button>
        <button data-testid="refresh-charts" onClick={props.onChartsRefresh}>
          refresh-charts
        </button>
      </div>
    ),
    StatusDisplay: ({ type }: any) => <div>{String(type)}</div>,
    Card: ({ children }: any) => <div>{children}</div>,
    CardBody: ({ children }: any) => <div>{children}</div>,
  };
});

vi.mock('@/components/features/workloads/DeleteWorkloadModal', () => ({
  default: (props: any) => {
    lastDeleteModalProps = props;
    return (
      <div>
        <div>{props.isOpen ? 'delete-modal-open' : 'delete-modal-closed'}</div>
        <button onClick={() => props.onConfirmAction(props.workload.id)}>
          confirm-delete
        </button>
      </div>
    );
  },
}));

vi.mock('@/components/features/workloads/GpuMetricsLoadingSkeleton', () => ({
  GpuMetricsLoadingSkeleton: () => <div>gpu-loading-skeleton</div>,
}));

vi.mock('@/components/features/workloads/GpuDeviceMetricsGrid', () => ({
  GpuDeviceMetricsGrid: (props: any) => {
    mockGpuMetricsGrid(props);
    return <div>gpu-grid</div>;
  },
}));

vi.mock('@/components/features/workloads/WorkloadBasicInfoCard', () => ({
  WorkloadBasicInfoCard: (props: any) => {
    mockWorkloadBasicInfoCard(props);
    return <div>basic-card</div>;
  },
}));

vi.mock('@/components/features/workloads/WorkloadTimelineCard', () => ({
  WorkloadTimelineCard: () => <div>timeline-card</div>,
}));

vi.mock('@/components/features/workloads/WorkloadClusterResourcesCard', () => ({
  WorkloadClusterResourcesCard: (props: any) => {
    mockClusterResourcesCard(props);
    return <div>resources-card</div>;
  },
}));

vi.mock('next-auth', () => ({
  getServerSession: vi.fn(),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: vi.fn(),
}));

vi.mock('@/services/server/workloads', () => ({
  getWorkload: vi.fn(),
}));

vi.mock('@/services/server/clusters', () => ({
  getClusterNodes: vi.fn(),
}));

const workload: WorkloadResponse = {
  id: 'workload-logic-id',
  type: WorkloadType.INFERENCE,
  displayName: 'logic-workload',
  createdBy: 'user@example.com',
  createdAt: '2025-10-07T19:48:00Z',
  updatedAt: '2025-10-07T19:53:00Z',
  status: WorkloadStatus.RUNNING,
  projectId: 'project-1',
  clusterId: 'cluster-1',
};

const clusterNodes = [{ id: 'node-1', name: 'node-host' }] as any;

describe('workloads/[id] logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastDeleteModalProps = undefined;
    mockUseIsLoading.mockReturnValue(false);
    vi.mocked(getWorkloadMetrics).mockResolvedValue({
      clusterId: 'cluster-1',
      clusterName: 'cluster-name',
      queueTime: 10,
      runningTime: 20,
      nodesInUse: 1,
      gpuDevicesInUse: 1,
    } as any);
    vi.mocked(getWorkloadVramUtilization).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(getWorkloadGpuUtilization).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(getWorkloadPowerUsage).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(deleteWorkload).mockResolvedValue({} as any);
    vi.mocked(getServerSession).mockResolvedValue({
      accessToken: 'token',
    } as any);
    vi.mocked(serverSideTranslations).mockResolvedValue({ i18n: true } as any);
    vi.mocked(getWorkload).mockResolvedValue(workload as any);
    vi.mocked(getClusterNodes).mockResolvedValue({ data: clusterNodes } as any);
  });

  it('updates chart range and refreshes with current period', async () => {
    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    await waitFor(() => {
      expect(getWorkloadMetrics).toHaveBeenCalledWith('workload-logic-id');
    });

    fireEvent.click(screen.getByTestId('change-range'));
    await waitFor(() => {
      expect(getWorkloadVramUtilization).toHaveBeenCalledWith(
        'workload-logic-id',
        expect.objectContaining({
          start: '2025-01-01T00:00:00.000Z',
          end: '2025-01-02T00:00:00.000Z',
        }),
      );
    });

    fireEvent.click(screen.getByTestId('refresh-charts'));
    await waitFor(() => {
      expect(vi.mocked(getWorkloadMetrics).mock.calls.length).toBeGreaterThan(
        1,
      );
    });
  });

  it('maps gpu metrics with null latest values for empty series', async () => {
    vi.mocked(getWorkloadVramUtilization).mockResolvedValue({
      gpuDevices: [
        {
          gpuUuid: 'gpu-uuid-1',
          gpuId: '0',
          hostname: 'node-host',
          metric: { values: [] },
        },
      ],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(getWorkloadGpuUtilization).mockResolvedValue({
      gpuDevices: [
        {
          gpuUuid: 'gpu-uuid-1',
          gpuId: '0',
          hostname: 'node-host',
          metric: {
            values: [{ timestamp: '2025-01-01T00:00:00Z', value: 75 }],
          },
        },
      ],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(getWorkloadPowerUsage).mockResolvedValue({
      gpuDevices: [
        {
          gpuUuid: 'gpu-uuid-1',
          gpuId: '0',
          hostname: 'node-host',
          metric: {
            values: [{ timestamp: '2025-01-01T00:00:00Z', value: 220 }],
          },
        },
      ],
      range: { start: '', end: '' },
    } as any);

    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    await waitFor(() => {
      expect(screen.getByText('gpu-grid')).toBeInTheDocument();
    });

    const devices = mockGpuMetricsGrid.mock.lastCall?.[0].devices ?? [];
    expect(devices).toHaveLength(1);
    expect(devices[0].vramUtilizationPct).toBeNull();
    expect(devices[0].gpuUtilizationPct).toBe(75);
    expect(devices[0].powerUsageW).toBe(220);
  });

  it('uses fallback series arrays and gpuId tiebreak sort when metric values are missing', async () => {
    vi.mocked(getWorkloadVramUtilization).mockResolvedValue({
      gpuDevices: [
        {
          gpuUuid: 'gpu-a',
          gpuId: '2',
          hostname: 'node-host',
          metric: undefined,
        },
        {
          gpuUuid: 'gpu-b',
          gpuId: '1',
          hostname: 'node-host',
          metric: undefined,
        },
      ],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(getWorkloadGpuUtilization).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    } as any);
    vi.mocked(getWorkloadPowerUsage).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    } as any);

    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    await waitFor(() => {
      expect(screen.getByText('gpu-grid')).toBeInTheDocument();
    });

    const devices = mockGpuMetricsGrid.mock.lastCall?.[0].devices ?? [];
    expect(devices.map((d: any) => d.gpuId)).toEqual(['1', '2']);
    expect(devices[0].vramUtilizationSeries).toEqual([]);
    expect(devices[0].gpuUtilizationSeries).toEqual([]);
    expect(devices[0].powerUsageSeries).toEqual([]);
  });

  it('treats a null metrics response as a failed query and keeps the card loading', async () => {
    vi.mocked(getWorkloadMetrics).mockResolvedValue(null as any);
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const metricsQueryKey = ['workload', 'workload-logic-id', 'metrics'];

    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper: ({ children }) => (
          <ProviderWrapper queryClient={queryClient}>
            {children}
          </ProviderWrapper>
        ),
      },
    );

    await waitFor(() => {
      expect(queryClient.getQueryState(metricsQueryKey)?.status).toBe('error');
    });
    expect(queryClient.getQueryState(metricsQueryKey)?.error?.message).toBe(
      'Workload metrics not found',
    );
    expect(mockClusterResourcesCard.mock.lastCall?.[0]).toEqual(
      expect.objectContaining({ isLoading: true }),
    );
  });

  it('shows loading skeleton while metrics are loading and no gpu devices exist', () => {
    mockUseIsLoading.mockReturnValue(true);

    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    expect(screen.getByText('gpu-loading-skeleton')).toBeInTheDocument();
  });

  it('shows no-gpu-metrics placeholder when not loading and no devices exist', () => {
    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    expect(
      screen.getByText('workloads:details.fields.noGpuMetrics'),
    ).toBeInTheDocument();
  });

  it('handles delete action success flow through modal confirm', async () => {
    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    expect(screen.getByText('delete-modal-closed')).toBeInTheDocument();
    fireEvent.click(screen.getByText('workloads:details.actions.delete'));
    await waitFor(() => {
      expect(screen.getByText('delete-modal-open')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText('confirm-delete'));
    await waitFor(() => {
      expect(deleteWorkload).toHaveBeenCalledWith(
        'workload-logic-id',
        expect.anything(),
      );
      expect(mockToastSuccess).toHaveBeenCalledWith(
        'workloads:list.actions.delete.notification.success',
      );
      expect(mockBack).toHaveBeenCalled();
    });
  });

  it('handles delete action error flow through modal confirm', async () => {
    vi.mocked(deleteWorkload).mockRejectedValueOnce(new Error('delete failed'));

    render(
      <WorkloadDetailPage workload={workload} clusterNodes={clusterNodes} />,
      {
        wrapper,
      },
    );

    fireEvent.click(screen.getByText('workloads:details.actions.delete'));
    fireEvent.click(screen.getByText('confirm-delete'));
    await waitFor(() => {
      expect(mockToastError).toHaveBeenCalledWith(
        'workloads:list.actions.delete.notification.error',
        expect.any(Error),
      );
    });
  });

  it('disables delete action for deleting/deleted workloads', () => {
    const { rerender } = render(
      <WorkloadDetailPage
        workload={{ ...workload, status: WorkloadStatus.DELETING }}
        clusterNodes={clusterNodes}
      />,
      { wrapper },
    );
    expect(screen.getByText('workloads:details.actions.delete')).toBeDisabled();

    rerender(
      <WorkloadDetailPage
        workload={{ ...workload, status: WorkloadStatus.DELETED }}
        clusterNodes={clusterNodes}
      />,
    );
    expect(screen.getByText('workloads:details.actions.delete')).toBeDisabled();
  });

  it('uses empty displayName fallback for header and basic info card name', () => {
    render(
      <WorkloadDetailPage
        workload={{ ...workload, displayName: '' }}
        clusterNodes={clusterNodes}
      />,
      { wrapper },
    );

    expect(
      screen.getByText(String(WorkloadStatus.RUNNING)),
    ).toBeInTheDocument();
    expect(mockWorkloadBasicInfoCard).toHaveBeenCalledWith(
      expect.objectContaining({
        name: '',
      }),
    );
  });

  it('returns empty cluster nodes when workload has no cluster id', async () => {
    vi.mocked(getWorkload).mockResolvedValueOnce({
      ...workload,
      clusterId: undefined,
    } as any);

    const result = await getServerSideProps({
      req: {},
      res: {},
      locale: 'en',
      params: { id: 'workload-logic-id' },
    } as any);

    expect(getClusterNodes).not.toHaveBeenCalled();
    expect(result).toEqual({
      props: {
        i18n: true,
        pageBreadcrumb: [{ title: 'Workload details' }],
        workload: {
          ...workload,
          clusterId: undefined,
        },
        clusterNodes: [],
      },
    });
  });

  it('falls back locale to en when locale is undefined in server props', async () => {
    await getServerSideProps({
      req: {},
      res: {},
      params: { id: 'workload-logic-id' },
    } as any);

    expect(serverSideTranslations).toHaveBeenCalledWith('en', [
      'common',
      'sharedComponents',
      'workloads',
    ]);
  });
});
