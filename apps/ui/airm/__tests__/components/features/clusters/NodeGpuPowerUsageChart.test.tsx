// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { act, fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { NodeGpuPowerUsageChart } from '@/components/features/clusters/NodeGpuPowerUsageChart/NodeGpuPowerUsageChart';

const mockUseQuery = vi.fn();
let latestBarChartProps: any;
let latestLegendProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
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
  BarChart: (props: any) => {
    latestBarChartProps = props;
    return (
      <button
        onClick={() =>
          props.tooltipCallback({
            active: true,
            payload: [
              { payload: { date: '2026-01-01T00:00:00Z', 'gpu-1': 199.5 } },
            ],
          })
        }
      >
        tooltip
      </button>
    );
  },
  DynamicValueLegend: (props: any) => {
    latestLegendProps = props;
    return (
      <button onClick={() => props.onCategoryClick?.('gpu-1')}>legend</button>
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
      seriesLabel: 'power',
      values: [{ timestamp: '2026-01-01T00:00:00Z', value: 199.567 }],
    },
  },
];

describe('NodeGpuPowerUsageChart', () => {
  beforeEach(() => {
    latestBarChartProps = undefined;
    latestLegendProps = undefined;
    mockUseQuery.mockImplementation(() => ({
      data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
      isLoading: false,
    }));
  });

  it('renders no-power-data fallback', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [], range: { start: '', end: '' } },
      isLoading: false,
    });
    render(<NodeGpuPowerUsageChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noPowerData'),
    ).toBeInTheDocument();
  });

  it('falls back to empty gpu list when query data is undefined', () => {
    mockUseQuery.mockReturnValue({
      data: undefined,
      isLoading: false,
    });
    render(<NodeGpuPowerUsageChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noPowerData'),
    ).toBeInTheDocument();
  });

  it('formats power values and toggles active legend category', () => {
    render(<NodeGpuPowerUsageChart {...baseProps} />);

    expect(latestBarChartProps.valueFormatter(199)).toBe('199W');
    expect(latestBarChartProps.valueFormatter(199.567)).toBe('199.57W');
    expect(latestLegendProps.valueFormatter(199.567)).toBe('199.57W');
    expect(latestLegendProps.unit).toBe('W');

    fireEvent.click(screen.getByText('tooltip'));
    expect(latestLegendProps.displayPoint).toEqual({
      date: '2026-01-01T00:00:00Z',
      'gpu-1': 199.5,
    });
    act(() => {
      latestBarChartProps.tooltipCallback({ active: true, payload: [] });
    });
    expect(latestLegendProps.displayPoint).toBeNull();

    fireEvent.click(screen.getByText('legend'));
    expect(latestBarChartProps.activeLegendProp).toBe('gpu-1');
    fireEvent.click(screen.getByText('legend'));
    expect(latestBarChartProps.activeLegendProp).toBeUndefined();
  });
});
