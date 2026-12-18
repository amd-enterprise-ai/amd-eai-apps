// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { act, fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { NodeGpuUtilizationChart } from '@/components/features/clusters/NodeGpuUtilizationChart/NodeGpuUtilizationChart';

const mockFetchNodeGpuUtilization = vi.fn();
const mockFetchNodeGpuVramUtilization = vi.fn();
const mockFetchNodeGpuClockSpeed = vi.fn();
const mockUseQuery = vi.fn();

let latestLineChartProps: any;
let latestLegendProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/services/app', () => ({
  fetchNodeGpuUtilization: (...args: unknown[]) =>
    mockFetchNodeGpuUtilization(...args),
  fetchNodeGpuVramUtilization: (...args: unknown[]) =>
    mockFetchNodeGpuVramUtilization(...args),
  fetchNodeGpuClockSpeed: (...args: unknown[]) =>
    mockFetchNodeGpuClockSpeed(...args),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (config: any) => mockUseQuery(config),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  Card: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  CardHeader: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  CardBody: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  Tabs: ({
    items,
    onSelectionChange,
    children,
  }: {
    items: Array<{ id: string; title: string }>;
    onSelectionChange: (id: string) => void;
    children?: (item: { id: string; title: string }) => React.ReactNode;
  }) => (
    <div>
      {items.map((item) => (
        <div key={item.id}>
          <button onClick={() => onSelectionChange(item.id)}>
            {item.title}
          </button>
          <div>{children?.(item)}</div>
        </div>
      ))}
    </div>
  ),
  Tab: () => null,
  LineChart: (props: any) => {
    latestLineChartProps = props;
    return (
      <div>
        <button
          onClick={() =>
            props.tooltipCallback({
              active: true,
              payload: [
                { payload: { date: '2026-01-01T00:00:00Z', 'gpu-1': 75 } },
              ],
            })
          }
        >
          tooltip-on
        </button>
      </div>
    );
  },
  DynamicValueLegend: (props: any) => {
    latestLegendProps = props;
    return (
      <button onClick={() => props.onCategoryClick?.('gpu-1')}>
        legend-click
      </button>
    );
  },
}));

const baseProps = {
  clusterId: 'cluster-1',
  nodeId: 'node-1',
  timeRange: {
    start: new Date('2026-01-01T00:00:00Z'),
    end: new Date('2026-01-01T01:00:00Z'),
  },
  selectedGpuDevices: new Set<string>(['all']),
  gpuColorMap: new Map([['gpu-uuid-1', 1]]),
  isDevicesLoading: false,
};

const oneDevice = [
  {
    gpuUuid: 'gpu-uuid-1',
    gpuId: '0',
    hostname: 'node-a',
    metric: {
      seriesLabel: 'metric',
      values: [
        { timestamp: '2026-01-01T00:00:00Z', value: 50 },
        { timestamp: '2026-01-01T00:01:00Z', value: 75.4 },
      ],
    },
  },
];

describe('NodeGpuUtilizationChart', () => {
  beforeEach(() => {
    latestLineChartProps = undefined;
    latestLegendProps = undefined;
    mockUseQuery.mockImplementation((config: any) => {
      config.queryFn?.();
      const key = config.queryKey[config.queryKey.length - 1];
      if (key === 'gpu-vram-utilization') {
        return {
          data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
          isLoading: false,
        };
      }
      if (key === 'gpu-clock-speed') {
        return {
          data: {
            gpuDevices: [
              {
                ...oneDevice[0],
                metric: {
                  seriesLabel: 'clock',
                  values: [
                    { timestamp: '2026-01-01T00:00:00Z', value: 1200 },
                    { timestamp: '2026-01-01T00:01:00Z', value: 2400 },
                  ],
                },
              },
            ],
            range: { start: '', end: '' },
          },
          isLoading: false,
        };
      }
      return {
        data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
        isLoading: false,
      };
    });
  });

  it('renders no-data fallback when active query has no devices', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [], range: { start: '', end: '' } },
      isLoading: false,
    });
    render(<NodeGpuUtilizationChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noData'),
    ).toBeInTheDocument();
  });

  it('uses percent formatter for memory tab and supports legend interactions', () => {
    render(<NodeGpuUtilizationChart {...baseProps} />);

    expect(latestLineChartProps.valueFormatter(42.3)).toBe('42%');
    expect(latestLegendProps.unit).toBe('%');
    fireEvent.click(screen.getByText('tooltip-on'));
    expect(latestLegendProps.displayPoint).toEqual({
      date: '2026-01-01T00:00:00Z',
      'gpu-1': 75,
    });

    fireEvent.click(screen.getByText('legend-click'));
    expect(latestLineChartProps.activeLegendProp).toBe('gpu-1');
    fireEvent.click(screen.getByText('legend-click'));
    expect(latestLineChartProps.activeLegendProp).toBeUndefined();
  });

  it('switches to clock tab and applies clock-specific chart settings', () => {
    render(<NodeGpuUtilizationChart {...baseProps} />);

    fireEvent.click(
      screen.getAllByText(
        'clusters:nodes.detail.deviceMetrics.gpuUtilization.tabClockSpeed',
      )[0],
    );

    expect(latestLineChartProps.valueFormatter(2400)).toBe('2400 MHz');
    expect(latestLineChartProps.yAxisTickCount).toBe(6);
    expect(latestLineChartProps.marginTop).toBe(20);
    expect(latestLineChartProps.maxValue).toBeDefined();
    expect(latestLegendProps.unit).toBe('MHz');
  });

  it('returns undefined maxValue for clock tab when there are no metric values', () => {
    mockUseQuery.mockImplementation((config: any) => {
      config.queryFn?.();
      const key = config.queryKey[config.queryKey.length - 1];
      if (key === 'gpu-clock-speed') {
        return {
          data: {
            gpuDevices: [
              { ...oneDevice[0], metric: { seriesLabel: 'clock', values: [] } },
            ],
            range: { start: '', end: '' },
          },
          isLoading: false,
        };
      }
      return {
        data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
        isLoading: false,
      };
    });

    render(<NodeGpuUtilizationChart {...baseProps} />);
    fireEvent.click(
      screen.getAllByText(
        'clusters:nodes.detail.deviceMetrics.gpuUtilization.tabClockSpeed',
      )[0],
    );
    expect(latestLineChartProps.maxValue).toBeUndefined();
  });

  it('uses empty values fallback when a device metric is missing', () => {
    mockUseQuery.mockImplementation((config: any) => {
      config.queryFn?.();
      const key = config.queryKey[config.queryKey.length - 1];
      if (key === 'gpu-clock-speed') {
        return {
          data: {
            gpuDevices: [
              {
                gpuUuid: 'gpu-uuid-1',
                gpuId: '0',
                hostname: 'node-a',
                metric: undefined,
              },
            ],
            range: { start: '', end: '' },
          },
          isLoading: false,
        };
      }
      return {
        data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
        isLoading: false,
      };
    });

    render(<NodeGpuUtilizationChart {...baseProps} />);
    fireEvent.click(
      screen.getAllByText(
        'clusters:nodes.detail.deviceMetrics.gpuUtilization.tabClockSpeed',
      )[0],
    );
    expect(latestLineChartProps.maxValue).toBeUndefined();
  });

  it('enables gpu-usage query when gpu usage tab is selected', () => {
    render(<NodeGpuUtilizationChart {...baseProps} />);
    fireEvent.click(
      screen.getAllByText(
        'clusters:nodes.detail.deviceMetrics.gpuUtilization.tabGpuUsage',
      )[0],
    );

    expect(
      mockUseQuery.mock.calls.some(
        ([cfg]) =>
          cfg.queryKey.includes('gpu-utilization') && cfg.enabled === true,
      ),
    ).toBe(true);
  });

  it('uses empty gpu list fallback when query data is undefined', () => {
    mockUseQuery.mockReturnValue({
      data: undefined,
      isLoading: false,
    });
    render(<NodeGpuUtilizationChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noData'),
    ).toBeInTheDocument();
  });

  it('clears hovered point for empty tooltip payload', () => {
    render(<NodeGpuUtilizationChart {...baseProps} />);
    fireEvent.click(screen.getByText('tooltip-on'));
    expect(latestLegendProps.displayPoint).not.toBeNull();
    act(() => {
      latestLineChartProps.tooltipCallback({ active: false, payload: [] });
    });
    expect(latestLegendProps.displayPoint).toBeNull();
  });
});
