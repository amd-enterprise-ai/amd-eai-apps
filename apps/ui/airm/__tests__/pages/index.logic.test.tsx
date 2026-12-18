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

import DashboardPage from '@/pages';
import { TimeRangePeriod } from '@amdenterpriseai/types';

const mockRouterPush = vi.fn();
const mockGetCurrentTimeRange = vi.fn();
const mockGetProjectDashboardUrl = vi.fn((id: string) => `/projects/${id}`);

let lastTableProps: any;
let lastAreaChartProps: any;
let lastBarChartProps: any;

vi.mock('next/router', () => ({
  default: { push: (...args: any[]) => mockRouterPush(...args) },
}));

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/hooks')>();
  return {
    ...actual,
    useLastQueryUpdated: () => 0,
  };
});

vi.mock('@/utils/projects', () => ({
  getProjectDashboardUrl: (id: string) => mockGetProjectDashboardUrl(id),
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/app')>();
  return {
    ...actual,
    getCurrentTimeRange: (...args: any[]) => mockGetCurrentTimeRange(...args),
  };
});

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-query')>();
  return {
    ...actual,
    useIsFetching: () => 0,
    useQuery: (config: any) => {
      const key = JSON.stringify(config.queryKey);
      if (key.includes('gpu-memory-utilization')) {
        return {
          data: { data: [], range: { timestamps: [] } },
          isLoading: false,
        };
      }
      if (key.includes('gpu-device-utilization')) {
        return {
          data: { data: [], range: { timestamps: [] } },
          isLoading: false,
        };
      }
      if (key.includes('project-utilization')) {
        return {
          data: {
            utilizationByProject: [
              {
                project: { id: 'project-1', name: 'Project One' },
                allocatedGpusCount: 4,
                utilizedGpusCount: 2,
                runningWorkloadsCount: 1,
                pendingWorkloadsCount: 1,
              },
            ],
            totalUtilizedGpusCount: 2,
            totalRunningWorkloadsCount: 1,
            totalPendingWorkloadsCount: 1,
          },
          isLoading: false,
        };
      }
      return {
        data: {
          totalClusterCount: 1,
          totalGpuNodeCount: 1,
          availableGpuCount: 2,
          totalGpuCount: 2,
          allocatedGpuCount: 1,
        },
        isLoading: false,
      };
    },
  };
});

vi.mock('@amdenterpriseai/components', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/components')>();
  return {
    ...actual,
    ClientSideDataTable: (props: any) => {
      lastTableProps = props;
      return <div>dashboard-table</div>;
    },
    ChartTimeSelector: (props: any) => (
      <div>
        <button
          data-testid="set-range"
          onClick={() =>
            props.onTimeRangeChange(TimeRangePeriod['24H'], {
              start: new Date('2025-01-01T00:00:00.000Z'),
              end: new Date('2025-01-02T00:00:00.000Z'),
            })
          }
        >
          set-range
        </button>
        <button data-testid="refresh-range" onClick={props.onChartsRefresh}>
          refresh-range
        </button>
      </div>
    ),
    AreaChart: (props: any) => {
      lastAreaChartProps = props;
      return <div>area-chart</div>;
    },
    BarChart: (props: any) => {
      lastBarChartProps = props;
      return <div>bar-chart</div>;
    },
    Card: ({ children }: any) => <div>{children}</div>,
    CardHeader: ({ children }: any) => <div>{children}</div>,
    CardBody: ({ children }: any) => <div>{children}</div>,
    HorizontalStatisticsCards: () => <div>stats-cards</div>,
    StatisticsCard: () => <div>stat-card</div>,
    RelevantDocs: () => <div>docs</div>,
  };
});

describe('dashboard page logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastTableProps = undefined;
    lastAreaChartProps = undefined;
    lastBarChartProps = undefined;
    mockGetCurrentTimeRange.mockReturnValue({
      start: new Date('2025-01-01T00:00:00.000Z'),
      end: new Date('2025-01-01T01:00:00.000Z'),
    });
  });

  it('covers chart formatter branches, table row handlers, and time-range callbacks', async () => {
    render(
      <DashboardPage
        clusterStats={{
          totalClusterCount: 1,
          totalNodeCount: 1,
          availableNodeCount: 1,
          totalGpuNodeCount: 1,
          availableGpuCount: 2,
          totalGpuCount: 2,
          allocatedGpuCount: 1,
        }}
      />,
    );

    await waitFor(() => {
      expect(lastAreaChartProps).toBeTruthy();
      expect(lastBarChartProps).toBeTruthy();
      expect(lastTableProps).toBeTruthy();
    });

    expect(lastAreaChartProps.valueFormatter(12.345)).toBe('12.35%');
    expect(lastAreaChartProps.valueFormatter(undefined)).toBe(
      'common:charts.nodata',
    );
    expect(lastBarChartProps.valueFormatter(3)).toBe('3%');
    expect(lastBarChartProps.valueFormatter(null)).toBe('common:charts.nodata');
    expect(lastAreaChartProps.onValueChange()).toBeUndefined();
    expect(lastBarChartProps.onValueChange()).toBeUndefined();

    lastTableProps.onRowPressed('project-1');
    expect(mockRouterPush).toHaveBeenCalledWith('/projects/project-1');

    mockRouterPush.mockClear();
    const openAction = lastTableProps.rowActions[0];
    openAction.onPress({ id: 'project-2' });
    expect(mockRouterPush).toHaveBeenCalledTimes(1);
    expect(mockRouterPush).toHaveBeenLastCalledWith('/projects/project-2');

    act(() => {
      fireEvent.click(screen.getByTestId('set-range'));
    });
    await waitFor(() => {
      expect(mockGetCurrentTimeRange).toHaveBeenCalledWith(
        TimeRangePeriod['1H'],
      );
    });

    act(() => {
      fireEvent.click(screen.getByTestId('refresh-range'));
    });
    expect(mockGetCurrentTimeRange).toHaveBeenCalledWith(
      TimeRangePeriod['24H'],
    );
  });
});
