// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import { useQuery } from '@tanstack/react-query';

import { NodeGpuDevicesTable } from '@/components/features/clusters/NodeGpuDevicesTable/NodeGpuDevicesTable';
import { NodeGpuDevicesTableField } from '@/types/enums/clusters';

const mockUseQuery = vi.mocked(useQuery);
const mockGetClusterNodeQueryKeyPrefix = vi.fn();

let capturedTableProps: any;

vi.mock('@tanstack/react-query', () => ({
  useQuery: vi.fn(),
}));

vi.mock('@/services/app', () => ({
  fetchNodeGpuDevices: vi.fn().mockResolvedValue({ gpuDevices: [] }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ClientSideDataTable: (props: any) => {
    capturedTableProps = props;
    return <div data-testid="gpu-devices-table" />;
  },
}));

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, params?: { value?: string }) => {
      if (key === 'units.celsius') return `${params?.value} C`;
      if (key === 'units.watts') return `${params?.value} W`;
      if (key === 'units.percent') return `${params?.value}%`;
      return key;
    },
  }),
}));

vi.mock('@/utils/cluster-nodes', () => ({
  getClusterNodeQueryKeyPrefix: (...args: unknown[]) =>
    mockGetClusterNodeQueryKeyPrefix(...args),
}));

vi.mock('@amdenterpriseai/utils/app', () => ({
  displayFixedNumber: (value: number, digits: number) => value.toFixed(digits),
  displayTimestamp: () => 'formatted-timestamp',
}));

describe('NodeGpuDevicesTable', () => {
  beforeEach(() => {
    capturedTableProps = undefined;
    mockGetClusterNodeQueryKeyPrefix.mockReset();
    mockGetClusterNodeQueryKeyPrefix.mockReturnValue(['cluster', 'node']);
    mockUseQuery.mockReset();
  });

  it('renders table with query-backed data and loading state', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [{ gpuId: '0' }] },
      isLoading: true,
    } as any);

    render(<NodeGpuDevicesTable clusterId="c1" nodeId="n1" />);

    expect(screen.getByTestId('gpu-devices-table')).toBeInTheDocument();
    expect(mockGetClusterNodeQueryKeyPrefix).toHaveBeenCalledWith('c1', 'n1');
    expect(mockUseQuery).toHaveBeenCalledWith(
      expect.objectContaining({
        queryKey: ['cluster', 'node', 'gpu-devices'],
      }),
    );
    const firstQueryConfig = mockUseQuery.mock.calls[0]?.[0] as unknown as {
      queryFn?: (context: unknown) => unknown;
    };
    expect(firstQueryConfig.queryFn).toBeTypeOf('function');
    firstQueryConfig.queryFn?.({} as unknown);
    expect(capturedTableProps.data).toEqual([{ gpuId: '0' }]);
    expect(capturedTableProps.isLoading).toBe(true);
  });

  it('renders all GPU field formatter variants', () => {
    mockUseQuery.mockReturnValue({
      data: { gpuDevices: [] },
      isLoading: false,
    } as any);

    render(<NodeGpuDevicesTable clusterId="c1" nodeId="n1" />);

    const renderers = capturedTableProps.customRenderers;
    const fullItem = {
      gpuId: '1',
      productName: 'MI300',
      temperature: 51.29,
      powerConsumption: 210.88,
      vramUtilization: 73.12,
      lastUpdated: '2025-01-01T00:00:00.000Z',
    };
    const fallbackItem = {
      gpuId: 'abc',
      productName: null,
      temperature: null,
      powerConsumption: null,
      vramUtilization: null,
      lastUpdated: null,
    };

    expect(renderers[NodeGpuDevicesTableField.GPU_ID](fullItem)).toBe('gpu-2');
    expect(renderers[NodeGpuDevicesTableField.GPU_ID](fallbackItem)).toBe(
      'gpu-abc',
    );
    expect(renderers[NodeGpuDevicesTableField.PRODUCT_NAME](fullItem)).toBe(
      'MI300',
    );
    expect(renderers[NodeGpuDevicesTableField.PRODUCT_NAME](fallbackItem)).toBe(
      '-',
    );
    expect(renderers[NodeGpuDevicesTableField.TEMPERATURE](fullItem)).toBe(
      '51.3 C',
    );
    expect(renderers[NodeGpuDevicesTableField.TEMPERATURE](fallbackItem)).toBe(
      '-',
    );
    expect(
      renderers[NodeGpuDevicesTableField.POWER_CONSUMPTION](fullItem),
    ).toBe('210.9 W');
    expect(
      renderers[NodeGpuDevicesTableField.POWER_CONSUMPTION](fallbackItem),
    ).toBe('-');
    expect(renderers[NodeGpuDevicesTableField.VRAM_UTILIZATION](fullItem)).toBe(
      '73.1%',
    );
    expect(
      renderers[NodeGpuDevicesTableField.VRAM_UTILIZATION](fallbackItem),
    ).toBe('-');
    expect(renderers[NodeGpuDevicesTableField.LAST_UPDATED](fullItem)).toBe(
      'formatted-timestamp',
    );
    expect(renderers[NodeGpuDevicesTableField.LAST_UPDATED](fallbackItem)).toBe(
      '-',
    );
  });
});
