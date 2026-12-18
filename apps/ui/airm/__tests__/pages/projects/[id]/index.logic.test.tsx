// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import ProjectPage from '@/pages/projects/[id]';

const mockPush = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockUseAccessControl = vi.fn();
const mockWindowOpen = vi.fn();
const mockUseIsFetching = vi.fn();
const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();
const mockT = vi.fn((k: string) => k);

let latestDropdownMenuProps: any;
let latestQuotaCardProps: any;
let latestGpuMemoryCardProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: mockT }),
}));

vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: 'project-1' },
    push: mockPush,
  }),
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
  useLastQueryUpdated: () => new Date('2026-01-01T00:00:00.000Z'),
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
    useQueryClient: () => ({
      invalidateQueries: mockInvalidateQueries,
    }),
    useIsFetching: (args: any) => mockUseIsFetching(args),
    useMutation: (cfg: any) => mockUseMutation(cfg),
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({
    children,
    onPress,
    'aria-label': ariaLabel,
  }: {
    children: React.ReactNode;
    onPress?: () => void;
    'aria-label'?: string;
  }) => (
    <button aria-label={ariaLabel} onClick={onPress}>
      {children}
    </button>
  ),
  Alert: ({ title }: { title: string }) => <div>{title}</div>,
  ChartTimeSelector: ({
    onChartsRefresh,
    onTimeRangeChange,
  }: {
    onChartsRefresh: () => void;
    onTimeRangeChange: (
      period: string,
      range: { start: Date; end: Date },
    ) => void;
  }) => (
    <div>
      <button onClick={onChartsRefresh}>refresh</button>
      <button
        onClick={() =>
          onTimeRangeChange('24H', {
            start: new Date('2026-01-01T00:00:00.000Z'),
            end: new Date('2026-01-01T23:59:59.000Z'),
          })
        }
      >
        change-range
      </button>
    </div>
  ),
  ConfirmationModal: ({ onConfirm }: { onConfirm: () => void }) => (
    <button onClick={onConfirm}>confirm-delete</button>
  ),
  Dropdown: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  DropdownTrigger: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  DropdownMenu: (props: any) => {
    latestDropdownMenuProps = props;
    return <div>{props.children}</div>;
  },
  DropdownItem: ({
    children,
    onPress,
  }: {
    children: React.ReactNode;
    onPress?: () => void;
  }) => <button onClick={onPress}>{children}</button>,
}));

vi.mock('@/components/features/projects', () => ({
  AverageGPUIdleTimeCard: () => <div>idle-card</div>,
  AverageWaitTimeCard: () => <div>wait-card</div>,
  GPUDeviceUsageCard: () => <div>gpu-device-card</div>,
  GPUMemoryUsageCard: (props: any) => {
    latestGpuMemoryCardProps = props;
    return <div>gpu-memory-card</div>;
  },
  ProjectWorkloadsStatsCard: () => <div>workload-stats-card</div>,
  ProjectWorkloadsTable: () => <div>workload-table</div>,
  QuotaUtilizationCard: (props: any) => {
    latestQuotaCardProps = props;
    return <div>quota-card</div>;
  },
}));

const baseProject = {
  id: 'project-1',
  name: 'Project A',
  status: 'READY',
  cluster: {
    workbenchBaseUrl: 'https://workbench.example.com/',
  },
};

describe('projects/[id] logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockT.mockImplementation((k: string) => k);
    latestDropdownMenuProps = undefined;
    latestQuotaCardProps = undefined;
    latestGpuMemoryCardProps = undefined;
    vi.spyOn(window, 'open').mockImplementation(mockWindowOpen);

    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockUseIsFetching.mockReturnValue(1);
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: () => cfg.onSuccess?.(),
    }));
    mockUseQuery.mockImplementation((cfg: any) => {
      const key = String(cfg.queryKey?.[2] ?? cfg.queryKey?.[1] ?? '');
      if (key === 'statuses') {
        return {
          data: { totalWorkloads: 3, statusCounts: [] },
          isLoading: false,
        };
      }
      if (key === 'gpu-memory-utilization') {
        return {
          data: {
            data: [
              {
                metadata: { label: 'utilizedGpuVram' },
                values: [{ timestamp: 't1', value: 4 }],
              },
              {
                metadata: { label: 'allocatedGpuVram' },
                values: [{ timestamp: 't1', value: 8 }],
              },
            ],
          },
          isLoading: false,
        };
      }
      if (key === 'gpu-device-utilization') {
        return {
          data: {
            data: [
              {
                metadata: { label: 'utilizedGpus' },
                values: [{ timestamp: 't1', value: 2 }],
              },
              {
                metadata: { label: 'allocatedGpus' },
                values: [{ timestamp: 't1', value: 4 }],
              },
            ],
          },
          isLoading: false,
        };
      }
      return { data: undefined, isLoading: false };
    });
  });

  it('maps utilization series into chart-card numerator and denominator data', () => {
    render(<ProjectPage project={baseProject as any} />);
    expect(latestQuotaCardProps.data).toEqual({
      numerator: [{ timestamp: 't1', value: 2 }],
      denominator: [{ timestamp: 't1', value: 4 }],
    });
    expect(latestGpuMemoryCardProps.data).toEqual({
      numerator: [{ timestamp: 't1', value: 4 }],
      denominator: [{ timestamp: 't1', value: 8 }],
    });
  });

  it('opens workbench URL with trailing slash stripped', () => {
    render(<ProjectPage project={baseProject as any} />);
    fireEvent.click(screen.getByText('dashboard.action.viewInAiwb'));
    expect(mockWindowOpen).toHaveBeenCalledWith(
      'https://workbench.example.com/Project A',
      '_blank',
      'noopener,noreferrer',
    );
  });

  it('runs delete success callback side effects', () => {
    render(<ProjectPage project={baseProject as any} />);
    fireEvent.click(screen.getByText('confirm-delete'));
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['projects'],
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'settings.delete.notification.success',
    );
    expect(mockPush).toHaveBeenCalledWith('/projects');
  });

  it('runs delete error callback side effects', () => {
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: () => cfg.onError?.(new Error('boom')),
    }));
    render(<ProjectPage project={baseProject as any} />);
    fireEvent.click(screen.getByText('confirm-delete'));
    expect(mockToastError).toHaveBeenCalled();
  });

  it('builds disabled dropdown keys and shows team-member alert for non-admin users', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(
      <ProjectPage
        project={
          {
            ...baseProject,
            cluster: { workbenchBaseUrl: 'ftp://invalid.example.com' },
          } as any
        }
      />,
    );
    expect(latestDropdownMenuProps.disabledKeys).toContain('viewInAiwb');
    expect(latestDropdownMenuProps.disabledKeys).toContain('delete');
    expect(
      screen.getByText('dashboard.action.teamMemberAlert.title'),
    ).toBeInTheDocument();
  });

  it('covers fallback utilization series when expected labels are missing', () => {
    mockUseQuery.mockImplementation((cfg: any) => {
      const key = String(cfg.queryKey?.[2] ?? cfg.queryKey?.[1] ?? '');
      if (key === 'statuses') {
        return {
          data: { totalWorkloads: 3, statusCounts: [] },
          isLoading: false,
        };
      }
      if (
        key === 'gpu-memory-utilization' ||
        key === 'gpu-device-utilization'
      ) {
        return {
          data: {
            data: [
              {
                metadata: { label: 'other' },
                values: [{ timestamp: 't1', value: 1 }],
              },
            ],
          },
          isLoading: false,
        };
      }
      return { data: undefined, isLoading: false };
    });

    render(<ProjectPage project={baseProject as any} />);
    expect(latestQuotaCardProps.data).toEqual({
      numerator: [],
      denominator: [],
    });
    expect(latestGpuMemoryCardProps.data).toEqual({
      numerator: [],
      denominator: [],
    });
  });

  it('refetches dashboard metrics for the newly selected time range', () => {
    render(<ProjectPage project={baseProject as any} />);
    mockUseQuery.mockClear();
    fireEvent.click(screen.getByText('change-range'));
    expect(mockUseQuery).toHaveBeenCalledWith(
      expect.objectContaining({
        queryKey: expect.arrayContaining([
          'gpu-device-utilization',
          {
            start: '2026-01-01T00:00:00.000Z',
            end: '2026-01-01T23:59:59.000Z',
          },
        ]),
      }),
    );
  });
});
