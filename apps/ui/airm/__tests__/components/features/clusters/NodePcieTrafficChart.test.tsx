// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { act, fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { NodePcieTrafficChart } from '@/components/features/clusters/NodePcieTrafficChart/NodePcieTrafficChart';

const mockUseQuery = vi.fn();
const mockDisplayHumanReadableBytes = vi.fn((v: number) => `${v}B`);
const mockFetchNodePcieBandwidth = vi.fn().mockResolvedValue({});
const mockFetchNodePcieEfficiency = vi.fn().mockResolvedValue({});
let latestLineChartProps: any;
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
  fetchNodePcieBandwidth: (...args: unknown[]) =>
    mockFetchNodePcieBandwidth(...args),
  fetchNodePcieEfficiency: (...args: unknown[]) =>
    mockFetchNodePcieEfficiency(...args),
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    displayHumanReadableBytes: (v: number) => mockDisplayHumanReadableBytes(v),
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
      <button
        onClick={() =>
          props.tooltipCallback({
            active: true,
            payload: [
              { payload: { date: '2026-01-01T00:00:00Z', 'gpu-1': 65 } },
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
      values: [{ timestamp: '2026-01-01T00:00:00Z', value: 12345 }],
    },
  },
];

describe('NodePcieTrafficChart', () => {
  beforeEach(() => {
    latestLineChartProps = undefined;
    latestLegendProps = undefined;
    mockDisplayHumanReadableBytes.mockClear();
    mockUseQuery.mockImplementation((config: any) => {
      config.queryFn?.();
      return {
        data: { gpuDevices: oneDevice, range: { start: '', end: '' } },
        isLoading: false,
      };
    });
  });

  it('renders no-data fallback when no devices are available', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [], range: { start: '', end: '' } },
      isLoading: false,
    });
    render(<NodePcieTrafficChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noData'),
    ).toBeInTheDocument();
  });

  it('formats bandwidth values and toggles legend active category', () => {
    render(<NodePcieTrafficChart {...baseProps} />);

    expect(latestLineChartProps.valueFormatter(1024)).toBe('1024B/s');
    expect(mockDisplayHumanReadableBytes).toHaveBeenCalledWith(1024);
    expect(latestLineChartProps.marginTop).toBe(20);
    expect(latestLineChartProps.maxValue).toBeUndefined();
    expect(latestLegendProps.unit).toBe('');

    fireEvent.click(screen.getByText('tooltip'));
    expect(latestLegendProps.displayPoint).toEqual({
      date: '2026-01-01T00:00:00Z',
      'gpu-1': 65,
    });

    fireEvent.click(screen.getByText('legend'));
    expect(latestLineChartProps.activeLegendProp).toBe('gpu-1');
    fireEvent.click(screen.getByText('legend'));
    expect(latestLineChartProps.activeLegendProp).toBeUndefined();
  });

  it('switches to performance tab and applies percent formatter + max', () => {
    render(<NodePcieTrafficChart {...baseProps} />);
    fireEvent.click(
      screen.getAllByText(
        'clusters:nodes.detail.deviceMetrics.pcieTraffic.tabPerformance',
      )[0],
    );

    expect(latestLineChartProps.valueFormatter(87.7)).toBe('88%');
    expect(latestLineChartProps.maxValue).toBe(100);
    expect(latestLineChartProps.marginTop).toBeUndefined();
    expect(latestLegendProps.unit).toBe('%');
    expect(
      mockUseQuery.mock.calls.some(
        ([cfg]) =>
          cfg.queryKey.includes('pcie-efficiency') && cfg.enabled === true,
      ),
    ).toBe(true);
  });

  it('uses empty-gpu fallback from undefined query data', () => {
    mockUseQuery.mockReturnValue({
      data: undefined,
      isLoading: false,
    });
    render(<NodePcieTrafficChart {...baseProps} />);
    expect(
      screen.getByText('clusters:nodes.detail.deviceMetrics.noData'),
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
    render(<NodePcieTrafficChart {...baseProps} />);
    fireEvent.click(screen.getByText('tooltip'));
    expect(latestLegendProps.displayPoint).not.toBeNull();
    act(() => {
      latestLineChartProps.tooltipCallback({ active: false, payload: [] });
    });
    expect(latestLegendProps.displayPoint).toBeNull();
  });
});
