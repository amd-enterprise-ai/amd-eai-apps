// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { act, fireEvent, render, screen } from '@testing-library/react';

import { TimeRangePeriod } from '@amdenterpriseai/types';

import { NodeDeviceMetricsSection } from '@/components/features/clusters/NodeDeviceMetricsSection/NodeDeviceMetricsSection';

const mockUseQuery = vi.fn();
const mockUseIsFetching = vi.fn();
const mockGetCurrentTimeRange = vi.fn();
const mockFetchNodeGpuDevices = vi.fn();
const mockUseLastQueryUpdated = vi.fn();
const mockTranslate = vi.fn(
  (k: string, _options?: Record<string, unknown>) => k,
);

let lastGpuSelectProps: any;
let lastTimeSelectorProps: any;
let lastUtilizationChartProps: any;
let lastTemperatureChartProps: any;
let lastPowerChartProps: any;
let lastPcieChartProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      mockTranslate(key, options),
  }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useLastQueryUpdated: (...args: unknown[]) => mockUseLastQueryUpdated(...args),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
    useIsFetching: (cfg: any) => mockUseIsFetching(cfg),
  };
});

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as Record<string, unknown>;
  return {
    ...actual,
    getCurrentTimeRange: (period: string) => mockGetCurrentTimeRange(period),
  };
});

vi.mock('@/services/app', async (importOriginal) => {
  const actual = (await importOriginal()) as Record<string, unknown>;
  return {
    ...actual,
    fetchNodeGpuDevices: (...args: unknown[]) =>
      mockFetchNodeGpuDevices(...args),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ChartTimeSelector: (props: any) => {
    lastTimeSelectorProps = props;
    return <button onClick={props.onChartsRefresh}>refresh-metrics</button>;
  },
}));

vi.mock(
  '@/components/features/clusters/NodeDeviceMetricsSection/GpuDeviceSelect',
  () => ({
    GpuDeviceSelect: (props: any) => {
      lastGpuSelectProps = props;
      return (
        <button onClick={() => props.onChange(new Set(['gpu-2']))}>
          select-device
        </button>
      );
    },
  }),
);

vi.mock(
  '@/components/features/clusters/NodeGpuUtilizationChart/NodeGpuUtilizationChart',
  () => ({
    NodeGpuUtilizationChart: (props: any) => {
      lastUtilizationChartProps = props;
      return <div>utilization-chart</div>;
    },
  }),
);

vi.mock(
  '@/components/features/clusters/NodeGpuTemperatureChart/NodeGpuTemperatureChart',
  () => ({
    NodeGpuTemperatureChart: (props: any) => {
      lastTemperatureChartProps = props;
      return <div>temperature-chart</div>;
    },
  }),
);

vi.mock(
  '@/components/features/clusters/NodeGpuPowerUsageChart/NodeGpuPowerUsageChart',
  () => ({
    NodeGpuPowerUsageChart: (props: any) => {
      lastPowerChartProps = props;
      return <div>power-chart</div>;
    },
  }),
);

vi.mock(
  '@/components/features/clusters/NodePcieTrafficChart/NodePcieTrafficChart',
  () => ({
    NodePcieTrafficChart: (props: any) => {
      lastPcieChartProps = props;
      return <div>pcie-chart</div>;
    },
  }),
);

describe('NodeDeviceMetricsSection', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTranslate.mockImplementation((k: string) => k);
    lastGpuSelectProps = undefined;
    lastTimeSelectorProps = undefined;
    lastUtilizationChartProps = undefined;
    lastTemperatureChartProps = undefined;
    lastPowerChartProps = undefined;
    lastPcieChartProps = undefined;

    mockGetCurrentTimeRange.mockImplementation((period: string) => {
      if (String(period).toLowerCase().includes('24')) {
        return {
          start: new Date('2026-01-01T00:00:00.000Z'),
          end: new Date('2026-01-01T23:59:59.000Z'),
        };
      }
      return {
        start: new Date('2026-01-01T00:00:00.000Z'),
        end: new Date('2026-01-01T01:00:00.000Z'),
      };
    });
    mockUseLastQueryUpdated.mockReturnValue(
      new Date('2026-01-01T01:00:00.000Z'),
    );
    mockUseIsFetching.mockReturnValue(1);
    mockUseQuery.mockImplementation(() => ({
      data: {
        gpuDevices: [
          { gpuUuid: 'uuid-2', gpuId: '1' },
          { gpuUuid: 'uuid-1', gpuId: '0' },
        ],
      },
      isLoading: false,
    }));
  });

  it('builds sorted gpu options and color map from device query data', () => {
    render(<NodeDeviceMetricsSection clusterId="c1" nodeId="n1" />);
    expect(lastGpuSelectProps.gpuDeviceOptions).toEqual([
      {
        key: 'all',
        label: 'clusters:nodes.detail.deviceMetrics.gpuDevice.allDevices',
      },
      { key: 'gpu-1', label: 'gpu-1', uuid: 'uuid-1' },
      { key: 'gpu-2', label: 'gpu-2', uuid: 'uuid-2' },
    ]);
    expect(lastGpuSelectProps.gpuColorMap.get('uuid-2')).toBe(0);
    expect(lastGpuSelectProps.gpuColorMap.get('uuid-1')).toBe(1);
  });

  it('propagates selected GPU device updates to all charts', () => {
    render(<NodeDeviceMetricsSection clusterId="c1" nodeId="n1" />);
    fireEvent.click(screen.getByText('select-device'));

    const expected = new Set(['gpu-2']);
    expect(lastUtilizationChartProps.selectedGpuDevices).toEqual(expected);
    expect(lastTemperatureChartProps.selectedGpuDevices).toEqual(expected);
    expect(lastPowerChartProps.selectedGpuDevices).toEqual(expected);
    expect(lastPcieChartProps.selectedGpuDevices).toEqual(expected);
  });

  it('updates chart time range on period change and refreshes with the selected period', () => {
    render(<NodeDeviceMetricsSection clusterId="c1" nodeId="n1" />);
    const newRange = {
      start: new Date('2026-01-01T00:00:00.000Z'),
      end: new Date('2026-01-01T23:59:59.000Z'),
    };
    act(() => {
      lastTimeSelectorProps.onTimeRangeChange(TimeRangePeriod['24H'], newRange);
    });

    expect(lastUtilizationChartProps.timeRange).toEqual(newRange);

    mockGetCurrentTimeRange.mockClear();
    fireEvent.click(screen.getByText('refresh-metrics'));
    expect(mockGetCurrentTimeRange).toHaveBeenCalledWith(
      TimeRangePeriod['24H'],
    );
  });

  it('passes loading state from gpu devices query to charts', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [] },
      isLoading: true,
    });
    render(<NodeDeviceMetricsSection clusterId="c1" nodeId="n1" />);
    expect(lastUtilizationChartProps.isDevicesLoading).toBe(true);
    expect(lastTemperatureChartProps.isDevicesLoading).toBe(true);
    expect(lastPowerChartProps.isDevicesLoading).toBe(true);
    expect(lastPcieChartProps.isDevicesLoading).toBe(true);
  });
});
