// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render, screen } from '@testing-library/react';

import AllocationSettings from '@/components/features/quotas/AllocationSettings';
import { QuotaAllocationEditFields } from '@/types/enums/quotas-form-fields';
import { QuotaResource } from '@/types/enums/quotas';

const mockT = vi.fn((k: string) => k);
const capturedSliderProps: any[] = [];

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: mockT }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  cn: (..._args: unknown[]) => 'cn',
  FormSliderNumberInput: (props: any) => {
    capturedSliderProps.push(props);
    return <div>{`slider-${props.name}`}</div>;
  },
  Table: {
    Root: ({ children }: any) => <div>{children}</div>,
    ScrollContainer: ({ children }: any) => <div>{children}</div>,
    Content: ({ children, 'aria-label': ariaLabel }: any) => (
      <div aria-label={ariaLabel}>{children}</div>
    ),
    Header: ({ columns, children }: any) => (
      <div>{columns.map((c: any) => children(c))}</div>
    ),
  },
  TableBody: ({ items, children }: any) => (
    <div>{items.map((item: any) => children(item))}</div>
  ),
  TableCell: ({ children }: any) => <div>{children}</div>,
  TableColumn: ({ children }: any) => <div>{children}</div>,
  TableRow: ({ children }: any) => <div>{children}</div>,
}));

describe('AllocationSettings', () => {
  const gib = 1024 * 1024 * 1024;
  const cluster = {
    id: 'c1',
    name: 'cluster-1',
    status: 'Healthy',
    lastHeartbeatAt: '2026-01-01T00:00:00.000Z',
    availableResources: {
      [QuotaResource.GPU]: 8,
      [QuotaResource.CPU]: 4000,
      [QuotaResource.RAM]: 12 * gib,
      [QuotaResource.DISK]: 30 * gib,
    },
    allocatedResources: {
      [QuotaResource.GPU]: 2,
      [QuotaResource.CPU]: 1000,
      [QuotaResource.RAM]: 4 * gib,
      [QuotaResource.DISK]: 10 * gib,
    },
    totalNodeCount: 1,
    availableNodeCount: 1,
    assignedQuotaCount: 1,
    gpuInfo: {
      name: 'MI300',
      vendor: 'amd',
      type: 'gpu',
      memoryBytesPerDevice: 1,
    },
    createdAt: '2026-01-01T00:00:00.000Z',
    gpuAllocationPercentage: 10,
    cpuAllocationPercentage: 10,
    memoryAllocationPercentage: 10,
  } as any;

  const quota = {
    status: 'Ready',
    [QuotaResource.GPU]: 1,
    [QuotaResource.CPU]: 500,
    [QuotaResource.RAM]: 1 * gib,
    [QuotaResource.DISK]: 2 * gib,
  } as any;

  const form = {
    watch: vi.fn(),
  } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    capturedSliderProps.length = 0;
    mockT.mockImplementation((k: string) => k);
    form.watch.mockImplementation(() => 0);
  });

  it('renders editable sliders with computed max values', () => {
    render(<AllocationSettings form={form} cluster={cluster} quota={quota} />);

    expect(capturedSliderProps).toHaveLength(4);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.GPU)
        .maxValue,
    ).toBe(7);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.CPU)
        .maxValue,
    ).toBe(3.5);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.RAM)
        .maxValue,
    ).toBe(9);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.DISK)
        .maxValue,
    ).toBe(22);
  });

  it('covers fallback branches when cluster and quota are missing', () => {
    render(
      <AllocationSettings
        form={form}
        cluster={undefined}
        quota={undefined as any}
      />,
    );

    expect(capturedSliderProps).toHaveLength(4);
    expect(capturedSliderProps.every((p) => p.maxValue === 0)).toBe(true);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.GPU)
        .isDisabled,
    ).toBe(true);
  });

  it('covers quota fallback branches when quota is undefined but cluster exists', () => {
    render(
      <AllocationSettings
        form={form}
        cluster={cluster}
        quota={undefined as any}
      />,
    );

    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.GPU)
        .maxValue,
    ).toBe(6);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.CPU)
        .maxValue,
    ).toBe(3);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.RAM)
        .maxValue,
    ).toBe(8);
    expect(
      capturedSliderProps.find((p) => p.name === QuotaAllocationEditFields.DISK)
        .maxValue,
    ).toBe(20);
  });

  it('renders readonly values and covers watch nullish and GB suffix branches', () => {
    form.watch.mockImplementation((field: string) => {
      if (field === QuotaAllocationEditFields.CPU) {
        return 3;
      }
      return undefined;
    });

    render(
      <AllocationSettings
        form={form}
        cluster={cluster}
        quota={quota}
        isReadonly
      />,
    );

    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getAllByText(/GB/).length).toBeGreaterThan(0);
    expect(capturedSliderProps).toHaveLength(0);
  });
});
