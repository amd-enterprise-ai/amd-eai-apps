// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { act, fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { NodeGpuTemperatureChart } from '@/components/features/clusters/NodeGpuTemperatureChart/NodeGpuTemperatureChart';

const mockUseQuery = vi.fn();
const mockFetchNodeGpuJunctionTemperature = vi.fn().mockResolvedValue({});
const mockFetchNodeGpuMemoryTemperature = vi.fn().mockResolvedValue({});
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

vi.mock('@/services/app', () => ({
  fetchNodeGpuJunctionTemperature: (...args: unknown[]) =>
    mockFetchNodeGpuJunctionTemperature(...args),
  fetchNodeGpuMemoryTemperature: (...args: unknown[]) =>
    mockFetchNodeGpuMemoryTemperature(...args),
}));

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
  BarChart: (props: any) => {
    latestBarChartProps = props;
    return (
      <button
        onClick={() =>
          props.tooltipCallback({
            active: true,
            payload: [
              { payload: { date: '2026-01-01T00:00:00Z', 'gpu-1': 78 } },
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
      seriesLabel: 'metric',
      values: [{ timestamp: '2026-01-01T00:00:00Z', value: 70.25 }],
    },
  },
];

describe('NodeGpuTemperatureChart', () => {
  beforeEach(() => {
    latestBarChartProps = undefined;
    latestLegendProps = undefined;
    mockUseQuery.mockImplementation((config: any) => {
      config.queryFn?.();
      return {
        data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
        isLoading: false,
      };
    });
  });

  it('renders no-temperature-data fallback', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [], range: { start: '', end: '' } },
      isLoading: false,
    });
    render(<NodeGpuTemperatureChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noTemperatureData'),
    ).toBeInTheDocument();
  });

  it('formats temperature values and handles tooltip + legend state', () => {
    render(<NodeGpuTemperatureChart {...baseProps} />);

    expect(latestBarChartProps.valueFormatter(72)).toBe('72°C');
    expect(latestBarChartProps.valueFormatter(72.26)).toBe('72.3°C');
    expect(latestLegendProps.unit).toBe('°C');

    fireEvent.click(screen.getByText('tooltip'));
    expect(latestLegendProps.displayPoint).toEqual({
      date: '2026-01-01T00:00:00Z',
      'gpu-1': 78,
    });

    fireEvent.click(screen.getByText('legend'));
    expect(latestBarChartProps.activeLegendProp).toBe('gpu-1');
    fireEvent.click(screen.getByText('legend'));
    expect(latestBarChartProps.activeLegendProp).toBeUndefined();
  });

  it('switches to memory tab and enables corresponding query', () => {
    render(<NodeGpuTemperatureChart {...baseProps} />);
    fireEvent.click(
      screen.getAllByText(
        'clusters:nodes.detail.deviceMetrics.gpuTemperature.tabMemoryTemperature',
      )[0],
    );

    expect(
      mockUseQuery.mock.calls.some(
        ([cfg]) =>
          cfg.queryKey.includes('memory-temperature') && cfg.enabled === true,
      ),
    ).toBe(true);
  });

  it('uses empty-gpu fallback from undefined query data', () => {
    mockUseQuery.mockReturnValue({
      data: undefined,
      isLoading: false,
    });
    render(<NodeGpuTemperatureChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noTemperatureData'),
    ).toBeInTheDocument();
  });

  it('clears tooltip point when payload is empty', () => {
    mockUseQuery.mockImplementation((config: any) => {
      config.queryFn?.();
      return {
        data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
        isLoading: false,
      };
    });
    render(<NodeGpuTemperatureChart {...baseProps} />);
    fireEvent.click(screen.getByText('tooltip'));
    expect(latestLegendProps.displayPoint).not.toBeNull();
    act(() => {
      latestBarChartProps.tooltipCallback({ active: false, payload: [] });
    });
    expect(latestLegendProps.displayPoint).toBeNull();
  });
});
