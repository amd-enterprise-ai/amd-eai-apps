// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import type React from 'react';

import { GpuDeviceSelect } from '@/components/features/clusters/NodeDeviceMetricsSection/GpuDeviceSelect';
import { ALL_DEVICES_KEY } from '@/constants/clusters/nodeDetail';

const mockGetChartColorBg = vi.fn();
const mockGetColorForGpuUuid = vi.fn();
let capturedSelectProps: any;

vi.mock('@amdenterpriseai/components', () => ({
  Select: ({
    children,
    renderValue,
    ...props
  }: {
    children: React.ReactNode;
    renderValue?: () => React.ReactNode;
    [k: string]: unknown;
  }) => {
    capturedSelectProps = props;
    return (
      <div data-testid="gpu-select">
        <div data-testid="render-value">{renderValue?.()}</div>
        {children}
      </div>
    );
  },
  SelectItem: ({
    children,
    startContent,
  }: {
    children: React.ReactNode;
    startContent?: React.ReactNode;
  }) => (
    <div data-testid="gpu-select-item">
      {startContent}
      <span>{children}</span>
    </div>
  ),
}));

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, params?: { count?: number }) => {
      if (key.includes('allDevices')) return 'All devices';
      if (key.includes('selectedCount')) return `${params?.count} selected`;
      return key;
    },
  }),
}));

vi.mock('@/utils/cluster-nodes', () => ({
  getChartColorBg: (...args: unknown[]) => mockGetChartColorBg(...args),
  getColorForGpuUuid: (...args: unknown[]) => mockGetColorForGpuUuid(...args),
}));

describe('GpuDeviceSelect', () => {
  const gpuOptions = [
    { key: ALL_DEVICES_KEY, label: 'All devices' },
    { key: 'gpu-1', label: 'gpu-1', uuid: 'uuid-1' },
    { key: 'gpu-2', label: 'gpu-2', uuid: 'uuid-2' },
  ];

  beforeEach(() => {
    capturedSelectProps = undefined;
    mockGetColorForGpuUuid.mockReset();
    mockGetChartColorBg.mockReset();
    mockGetColorForGpuUuid.mockReturnValue('blue');
    mockGetChartColorBg.mockImplementation((color: string) => `bg-${color}`);
  });

  it('renders options and uses translation-based render value for all devices', () => {
    render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set([ALL_DEVICES_KEY])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map([['uuid-1', 0]])}
        onChange={vi.fn()}
      />,
    );

    expect(screen.getByTestId('gpu-select')).toBeInTheDocument();
    expect(screen.getByTestId('render-value')).toHaveTextContent('All devices');
    expect(screen.getAllByTestId('gpu-select-item')).toHaveLength(3);
    expect(mockGetColorForGpuUuid).toHaveBeenCalledWith(
      'uuid-1',
      expect.any(Map),
      expect.any(Array),
    );
    expect(mockGetChartColorBg).toHaveBeenCalled();
  });

  it('renders single selected GPU value and selected-count value', () => {
    const { rerender } = render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set(['gpu-1'])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map()}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByTestId('render-value')).toHaveTextContent('gpu-1');

    rerender(
      <GpuDeviceSelect
        selectedGpuDevices={new Set(['gpu-1', 'gpu-2'])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map()}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByTestId('render-value')).toHaveTextContent('2 selected');
  });

  it('selection change restores all-devices when selection becomes empty', () => {
    const onChange = vi.fn();
    render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set(['gpu-1'])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map()}
        onChange={onChange}
      />,
    );

    capturedSelectProps.onSelectionChange(new Set());
    expect(onChange).toHaveBeenCalledWith(new Set([ALL_DEVICES_KEY]));
  });

  it('selection change keeps only all-devices when newly selected', () => {
    const onChange = vi.fn();
    render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set(['gpu-1'])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map()}
        onChange={onChange}
      />,
    );

    capturedSelectProps.onSelectionChange(new Set([ALL_DEVICES_KEY, 'gpu-2']));
    expect(onChange).toHaveBeenCalledWith(new Set([ALL_DEVICES_KEY]));
  });

  it('selection change removes all-devices when already selected and user adds specific devices', () => {
    const onChange = vi.fn();
    render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set([ALL_DEVICES_KEY])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map()}
        onChange={onChange}
      />,
    );

    capturedSelectProps.onSelectionChange(new Set([ALL_DEVICES_KEY, 'gpu-2']));
    expect(onChange).toHaveBeenCalledWith(new Set(['gpu-2']));
  });

  it('selection change passes normal device-only selection through', () => {
    const onChange = vi.fn();
    render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set(['gpu-1'])}
        gpuDeviceOptions={gpuOptions}
        gpuColorMap={new Map()}
        onChange={onChange}
      />,
    );

    capturedSelectProps.onSelectionChange(new Set(['gpu-1', 'gpu-2']));
    expect(onChange).toHaveBeenCalledWith(new Set(['gpu-1', 'gpu-2']));
  });

  it('uses gray swatch fallback for specific device options without uuid', () => {
    render(
      <GpuDeviceSelect
        selectedGpuDevices={new Set(['gpu-3'])}
        gpuDeviceOptions={[
          { key: ALL_DEVICES_KEY, label: 'All devices' },
          { key: 'gpu-3', label: 'gpu-3' },
        ]}
        gpuColorMap={new Map()}
        onChange={vi.fn()}
      />,
    );

    expect(mockGetChartColorBg).toHaveBeenCalledWith('gray');
  });
});
