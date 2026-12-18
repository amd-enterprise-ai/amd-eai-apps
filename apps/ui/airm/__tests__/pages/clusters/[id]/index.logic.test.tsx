// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import ClusterPage from '@/pages/clusters/[id]';
import { ClusterStatus } from '@/types/enums/cluster-status';

const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockUseAccessControl = vi.fn();
const mockRouterPush = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockRollupTimeSeriesData = vi.fn();
const mockTransformTimeSeriesDataToChartData = vi.fn();
const mockGetCurrentTimeRange = vi.fn();
const mockGetTickGap = vi.fn();
const mockT = vi.fn((k: string) => k);

let lastActionsToolbarProps: any;
let lastDropdownMenuProps: any;
let lastBarChartProps: any;
let lastChartSelectorProps: any;
let lastDeleteMutationConfig: any;
let lastProjectTableProps: any;
let lastNodesTableProps: any;

vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: 'c1' },
    push: mockRouterPush,
  }),
}));

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: mockT }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({
    isOpen: true,
    onOpen: vi.fn(),
    onOpenChange: vi.fn(),
  }),
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
    useMutation: (cfg: any) => mockUseMutation(cfg),
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
  };
});

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as Record<string, unknown>;
  return {
    ...actual,
    getCurrentTimeRange: (period: string) => mockGetCurrentTimeRange(period),
    getTickGap: (period: string) => mockGetTickGap(period),
    rollupTimeSeriesData: (...args: unknown[]) =>
      mockRollupTimeSeriesData(...args),
    transformTimeSeriesDataToChartData: (...args: unknown[]) =>
      mockTransformTimeSeriesDataToChartData(...args),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  Accordion: ({ children }: any) => <div>{children}</div>,
  AccordionItem: ({ children }: any) => <div>{children}</div>,
  Alert: ({ title, description }: any) => (
    <div>
      {title}
      {description}
    </div>
  ),
  ActionButton: ({ children, endContent, ...props }: any) => (
    <button {...props}>
      {children}
      {endContent}
    </button>
  ),
  ActionsToolbar: (props: any) => {
    lastActionsToolbarProps = props;
    return (
      <div>
        <button
          onClick={() => props.onFilterChange({ search: ['gpu-node-2'] })}
        >
          trigger-search-filter
        </button>
        {props.endContent}
      </div>
    );
  },
  BarChart: (props: any) => {
    lastBarChartProps = props;
    return <div>gpu-bar-chart</div>;
  },
  Card: ({ children }: any) => <div>{children}</div>,
  CardHeader: ({ children }: any) => <div>{children}</div>,
  CardBody: ({ children }: any) => <div>{children}</div>,
  ChartTimeSelector: (props: any) => {
    lastChartSelectorProps = props;
    return (
      <button
        onClick={() => {
          props.onTimeRangeChange('24H', {
            start: new Date('2026-01-01T00:00:00.000Z'),
            end: new Date('2026-01-01T23:59:59.000Z'),
          });
          props.onChartsRefresh();
        }}
      >
        chart-time-selector
      </button>
    );
  },
  ConfirmationModal: ({ onConfirm }: any) => (
    <button onClick={onConfirm}>confirm-delete-cluster</button>
  ),
  Dropdown: ({ children }: any) => <div>{children}</div>,
  DropdownTrigger: ({ children }: any) => <div>{children}</div>,
  DropdownMenu: (props: any) => {
    lastDropdownMenuProps = props;
    return <div>{props.children}</div>;
  },
  DropdownItem: ({ children, onPress }: any) => (
    <button onClick={onPress}>{children}</button>
  ),
}));

vi.mock('@/components/features/clusters', () => ({
  ClusterStats: () => <div>cluster-stats</div>,
  EditCluster: () => <div>edit-cluster</div>,
}));

vi.mock('@/components/features/clusters/ClusterNodes', () => ({
  ClusterNodesTable: (props: any) => {
    lastNodesTableProps = props;
    return <div>cluster-nodes-table</div>;
  },
}));

vi.mock('@/components/features/projects', () => ({
  ProjectTable: (props: any) => {
    lastProjectTableProps = props;
    return <div>project-table</div>;
  },
}));

vi.mock('@/components/features/clusters/ClusterKubeConfig', () => ({
  default: () => <div>cluster-kube-config</div>,
}));

const baseCluster = {
  id: 'c1',
  name: 'cluster-1',
  status: ClusterStatus.HEALTHY,
  kubeApiUrl: 'https://kube.example.com',
  workbenchBaseUrl: 'https://workbench.example.com',
  allocatedResources: {
    cpuMilliCores: 4000,
    memoryBytes: 1000,
    ephemeralStorageBytes: 1000,
    gpuCount: 2,
  },
  availableResources: {
    cpuMilliCores: 12000,
    memoryBytes: 8000,
    ephemeralStorageBytes: 8000,
    gpuCount: 6,
  },
  totalNodeCount: 2,
  availableNodeCount: 2,
  assignedQuotaCount: 1,
  gpuInfo: { name: 'MI300', vendor: 'AMD', type: 'x', memoryBytesPerDevice: 1 },
  createdAt: '2026-01-01T00:00:00.000Z',
  lastHeartbeatAt: '2026-01-01T00:00:00.000Z',
  gpuAllocationPercentage: 20,
  cpuAllocationPercentage: 20,
  memoryAllocationPercentage: 20,
};

const baseProps = {
  cluster: baseCluster as any,
  clusterNodesResponse: {
    data: [
      { id: 'n1', name: 'gpu-node-1', gpuInfo: { name: 'MI300' } },
      { id: 'n2', name: 'gpu-node-2', gpuInfo: { name: 'MI300' } },
    ],
  } as any,
  projectsResponse: {
    data: [
      { id: 'p1', name: 'alpha' },
      { id: 'p2', name: 'gpu-node-2 project' },
    ],
  } as any,
  workloadsStats: {
    name: 'cluster-1',
    totalWorkloads: 1,
    statusCounts: [],
  } as any,
};

describe('clusters/[id] logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockT.mockImplementation((k: string) => k);
    lastActionsToolbarProps = undefined;
    lastDropdownMenuProps = undefined;
    lastBarChartProps = undefined;
    lastChartSelectorProps = undefined;
    lastDeleteMutationConfig = undefined;
    lastProjectTableProps = undefined;
    lastNodesTableProps = undefined;

    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockGetTickGap.mockReturnValue(10);
    mockGetCurrentTimeRange.mockImplementation(() => ({
      start: new Date('2026-01-01T00:00:00.000Z'),
      end: new Date('2026-01-01T01:00:00.000Z'),
    }));
    mockRollupTimeSeriesData.mockImplementation((data) => data.data);
    mockTransformTimeSeriesDataToChartData.mockReturnValue({
      data: [{ date: '10:00', p1: 30 }],
      categories: ['p1'],
    });

    mockUseQuery.mockImplementation((cfg: any) => {
      const key = Array.isArray(cfg.queryKey) ? cfg.queryKey[0] : cfg.queryKey;
      if (key === 'cluster') {
        return { data: cfg.initialData };
      }
      if (key === 'gpu-device-utilization') {
        return {
          data: {
            data: [{ project: 'p1' }, { project: 'p2' }, { project: 'p3' }],
            range: { timestamps: ['a', 'b'] },
          },
          isFetching: false,
          dataUpdatedAt: 1,
        };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[1] === 'projects') {
        return { data: baseProps.projectsResponse };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[1] === 'nodes') {
        return { data: baseProps.clusterNodesResponse };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[2] === 'stats') {
        return { data: baseProps.workloadsStats };
      }
      return { data: cfg.initialData };
    });

    mockUseMutation.mockImplementation((cfg: any) => {
      lastDeleteMutationConfig = cfg;
      return {
        isPending: false,
        mutate: vi.fn(),
      };
    });
  });

  it('builds disabled dropdown keys for non-admin and missing urls', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(
      <ClusterPage
        {...baseProps}
        cluster={{
          ...baseProps.cluster,
          kubeApiUrl: undefined,
          workbenchBaseUrl: 'ftp://invalid.example.com',
        }}
      />,
    );
    expect(lastDropdownMenuProps.disabledKeys).toEqual([
      'viewConfig',
      'viewInAiwb',
      'edit',
      'delete',
      'viewWorkloads',
    ]);
    expect(
      screen.getByText(/actions\.teamMemberAlert\.title/),
    ).toBeInTheDocument();
  });

  it('applies shared search filter to both tables', async () => {
    render(<ClusterPage {...baseProps} />);
    lastActionsToolbarProps.onFilterChange({ search: ['gpu-node-2'] });
    await waitFor(() => {
      expect(lastNodesTableProps.clusterNodes).toEqual([
        { id: 'n2', name: 'gpu-node-2', gpuInfo: { name: 'MI300' } },
      ]);
      expect(lastProjectTableProps.projects).toEqual([
        { id: 'p2', name: 'gpu-node-2 project' },
      ]);
    });
  });

  it('resets filters when search is missing', async () => {
    render(<ClusterPage {...baseProps} />);
    lastActionsToolbarProps.onFilterChange({ search: ['gpu-node-2'] });
    await waitFor(() => {
      expect(lastNodesTableProps.clusterNodes).toHaveLength(1);
      expect(lastProjectTableProps.projects).toHaveLength(1);
    });

    lastActionsToolbarProps.onFilterChange({});
    await waitFor(() => {
      expect(lastNodesTableProps.clusterNodes).toHaveLength(2);
      expect(lastProjectTableProps.projects).toHaveLength(2);
    });
  });

  it('rolls up utilization chart data when point count is greater than four', () => {
    mockUseQuery.mockImplementation((cfg: any) => {
      if (
        Array.isArray(cfg.queryKey) &&
        cfg.queryKey[0] === 'gpu-device-utilization'
      ) {
        return {
          data: {
            data: [{ p: 1 }, { p: 2 }, { p: 3 }, { p: 4 }, { p: 5 }],
            range: { timestamps: ['a'] },
          },
          isFetching: false,
          dataUpdatedAt: 1,
        };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[1] === 'projects') {
        return { data: baseProps.projectsResponse };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[1] === 'nodes') {
        return { data: baseProps.clusterNodesResponse };
      }
      return { data: cfg.initialData };
    });
    render(<ClusterPage {...baseProps} />);
    expect(mockRollupTimeSeriesData).toHaveBeenCalled();
    expect(lastBarChartProps.data).toEqual([{ date: '10:00', p1: 30 }]);
  });

  it('handles delete success and error callbacks', () => {
    render(<ClusterPage {...baseProps} />);
    lastDeleteMutationConfig.onSuccess();
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['clusters'],
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'list.actions.delete.notification.success',
    );
    expect(mockRouterPush).toHaveBeenCalledWith('/clusters');

    lastDeleteMutationConfig.onError(new Error('failed'));
    expect(mockToastError).toHaveBeenCalledWith(
      'list.actions.delete.notification.error',
      expect.any(Error),
    );
  });

  it('updates time period and refreshes using latest period', () => {
    render(<ClusterPage {...baseProps} />);
    fireEvent.click(screen.getByText('chart-time-selector'));
    expect(mockGetCurrentTimeRange).toHaveBeenCalledWith('24H');
  });

  it('handles workload navigation and valid AIWB open action', () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null);
    render(<ClusterPage {...baseProps} />);

    fireEvent.click(screen.getByText('workloads.actions.view'));
    expect(mockRouterPush).toHaveBeenCalledWith('/clusters/c1/workloads');

    fireEvent.click(screen.getByText('actions.viewInAiwb.label'));
    expect(openSpy).toHaveBeenCalledWith(
      'https://workbench.example.com',
      '_blank',
      'noopener,noreferrer',
    );
    openSpy.mockRestore();
  });

  it('returns empty table data when projects and nodes query data are missing', async () => {
    mockUseQuery.mockImplementation((cfg: any) => {
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[1] === 'projects') {
        return { data: { data: undefined } };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[1] === 'nodes') {
        return { data: { data: undefined } };
      }
      if (Array.isArray(cfg.queryKey) && cfg.queryKey[2] === 'stats') {
        return { data: baseProps.workloadsStats };
      }
      return { data: cfg.initialData };
    });

    render(<ClusterPage {...baseProps} />);

    await waitFor(() => {
      expect(lastNodesTableProps.clusterNodes).toEqual([]);
      expect(lastProjectTableProps.projects).toEqual([]);
    });
  });

  it('formats non-number chart values as no-data text', () => {
    render(<ClusterPage {...baseProps} />);
    expect(lastBarChartProps.valueFormatter(12.3456)).toBe('12.35%');
    expect(lastBarChartProps.valueFormatter('n/a')).toBe(
      'common:charts.nodata',
    );
    expect(lastBarChartProps.onValueChange()).toBeUndefined();
  });

  it('does not open AIWB link for invalid workbench url', () => {
    const openSpy = vi.spyOn(window, 'open').mockImplementation(() => null);
    render(
      <ClusterPage
        {...baseProps}
        cluster={{
          ...baseProps.cluster,
          workbenchBaseUrl: 'ftp://invalid.example.com',
        }}
      />,
    );

    fireEvent.click(screen.getByText('actions.viewInAiwb.label'));
    expect(openSpy).not.toHaveBeenCalled();
    openSpy.mockRestore();
  });
});
