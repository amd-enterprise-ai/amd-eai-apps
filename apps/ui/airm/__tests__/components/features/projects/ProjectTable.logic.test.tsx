// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';
import router from 'next/router';

import { ProjectTable } from '@/components/features/projects/ProjectTable';
import { ProjectStatus } from '@/types/enums/projects';
import { ProjectTableField } from '@/types/enums/project-table-fields';

const mockWindowOpen = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockDeleteOpen = vi.fn();
const mockDeleteOpenChange = vi.fn();
const mockUseAccessControl = vi.fn();
const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();

let latestTableProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('next/router', () => ({
  default: {
    push: vi.fn(),
  },
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({
    isOpen: true,
    onOpen: mockDeleteOpen,
    onOpenChange: mockDeleteOpenChange,
  }),
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as Record<string, unknown>;
  return {
    ...actual,
    formatGpuAllocation: (v: number) => `gpu:${v}`,
    formatCpuAllocation: (v: number) => `cpu:${v}`,
    formatMemoryAllocation: (v: number) => `mem:${v}`,
    isHttpUrl: (u: string) =>
      u.startsWith('http://') || u.startsWith('https://'),
    stripTrailingSlashes: (u: string) => u.replace(/\/+$/, ''),
  };
});

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
    useQuery: (cfg: any) => mockUseQuery(cfg),
    useMutation: (cfg: any) => mockUseMutation(cfg),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ClientSideDataTable: (props: any) => {
    latestTableProps = props;
    return (
      <div>
        <button onClick={() => props.onRowPressed?.(props.data[0].id)}>
          row-press
        </button>
        <button
          onClick={() =>
            props.rowActions
              ?.find((a: any) => a.key === 'openDetails')
              ?.onPress(props.data[0])
          }
        >
          action-open
        </button>
        <button
          onClick={() =>
            props.rowActions
              ?.find((a: any) => a.key === 'viewInAiwb')
              ?.onPress(props.data[0])
          }
        >
          action-workbench
        </button>
        <button
          onClick={() =>
            props.rowActions
              ?.find((a: any) => a.key === 'delete')
              ?.onPress(props.data[1])
          }
        >
          action-delete
        </button>
      </div>
    );
  },
  ConfirmationModal: ({ onConfirm }: { onConfirm: () => void }) => (
    <button onClick={onConfirm}>confirm-delete</button>
  ),
  StatusDisplay: ({ additionalProps }: { additionalProps?: unknown }) => (
    <div>{additionalProps ? 'status-has-help' : 'status-no-help'}</div>
  ),
  StatusError: ({ statusReason }: { statusReason: string }) => (
    <div>{statusReason}</div>
  ),
  Tooltip: ({
    content,
    children,
  }: {
    content: string;
    children: React.ReactNode;
  }) => (
    <span>
      {children}
      <span>{content}</span>
    </span>
  ),
}));

const baseProjects = [
  {
    id: 'p1',
    name: 'alpha',
    status: ProjectStatus.FAILED,
    statusReason: 'quota fail',
    quota: { gpuCount: 2, cpuMilliCores: 1000, memoryBytes: 1024 },
    cluster: { workbenchBaseUrl: 'https://workbench.example.com/' },
    gpuAllocationPercentage: 10,
    cpuAllocationPercentage: 20,
    memoryAllocationPercentage: 30,
    gpuAllocationExceeded: true,
    cpuAllocationExceeded: true,
    memoryAllocationExceeded: true,
  },
  {
    id: 'p2',
    name: 'beta',
    status: ProjectStatus.READY,
    statusReason: null,
    quota: { gpuCount: 4, cpuMilliCores: 2000, memoryBytes: 2048 },
    cluster: { workbenchBaseUrl: 'https://workbench.example.com' },
    gpuAllocationPercentage: 40,
    cpuAllocationPercentage: 50,
    memoryAllocationPercentage: 60,
    gpuAllocationExceeded: false,
    cpuAllocationExceeded: false,
    memoryAllocationExceeded: false,
  },
];

describe('ProjectTable logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    latestTableProps = undefined;
    vi.spyOn(window, 'open').mockImplementation(mockWindowOpen);
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockUseQuery.mockReturnValue({ data: { data: [{ id: 'p1' }] } });
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: () => cfg.onSuccess?.(),
    }));
  });

  it('handles row press and open-details action navigation', () => {
    render(<ProjectTable projects={baseProjects as any} />);
    fireEvent.click(screen.getByText('row-press'));
    fireEvent.click(screen.getByText('action-open'));
    expect(router.push).toHaveBeenCalledWith('/projects/p1');
    expect(router.push).toHaveBeenCalledTimes(2);
  });

  it('opens workbench with stripped trailing slash', () => {
    render(<ProjectTable projects={baseProjects as any} />);
    fireEvent.click(screen.getByText('action-workbench'));
    expect(mockWindowOpen).toHaveBeenCalledWith(
      'https://workbench.example.com/alpha',
      '_blank',
      'noopener,noreferrer',
    );
  });

  it('executes delete success side effects', () => {
    render(<ProjectTable projects={baseProjects as any} />);
    fireEvent.click(screen.getByText('action-delete'));
    expect(mockDeleteOpen).toHaveBeenCalled();
    fireEvent.click(screen.getByText('confirm-delete'));
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['projects'],
    });
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['cluster', 'projects'],
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'settings.delete.notification.success',
    );
  });

  it('executes delete error side effects', () => {
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: () => cfg.onError?.(new Error('delete failed')),
    }));
    render(<ProjectTable projects={baseProjects as any} />);
    fireEvent.click(screen.getByText('action-delete'));
    fireEvent.click(screen.getByText('confirm-delete'));
    expect(mockToastError).toHaveBeenCalled();
    expect(mockDeleteOpenChange).toHaveBeenCalled();
  });

  it('covers status renderer, warning tooltips, and non-admin row/access predicates', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(<ProjectTable projects={baseProjects as any} />);

    const statusNode = latestTableProps.customRenderers[
      ProjectTableField.STATUS
    ](baseProjects[0]);
    const gpuNode = latestTableProps.customRenderers[
      ProjectTableField.GPU_ALLOCATION
    ](baseProjects[0]);
    const cpuNode = latestTableProps.customRenderers[
      ProjectTableField.CPU_ALLOCATION
    ](baseProjects[0]);
    const memNode = latestTableProps.customRenderers[
      ProjectTableField.MEMORY_ALLOCATION
    ](baseProjects[0]);

    render(
      <div>
        <div>{statusNode}</div>
        <div>{gpuNode}</div>
        <div>{cpuNode}</div>
        <div>{memNode}</div>
      </div>,
    );

    expect(screen.getByText('status-has-help')).toBeInTheDocument();
    expect(
      screen.getByText('list.projects.warnings.gpuWarning'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('list.projects.warnings.cpuWarning'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('list.projects.warnings.memoryWarning'),
    ).toBeInTheDocument();
    expect(
      latestTableProps.rowActions.find((a: any) => a.key === 'delete')
        .isDisabled,
    ).toBe(true);
    expect(latestTableProps.isRowDisabled(baseProjects[0])).toBe(false);
    expect(latestTableProps.isRowDisabled(baseProjects[1])).toBe(true);
    expect(
      latestTableProps.rowActions
        .find((a: any) => a.key === 'viewInAiwb')
        .isDisabled({
          ...baseProjects[0],
          cluster: { workbenchBaseUrl: 'ftp://bad' },
        }),
    ).toBe(true);

    expect(
      latestTableProps.customComparator[ProjectTableField.GPU_ALLOCATION](
        baseProjects[0],
        baseProjects[1],
      ),
    ).toBeLessThan(0);
    expect(
      latestTableProps.customComparator[ProjectTableField.CPU_ALLOCATION](
        baseProjects[0],
        baseProjects[1],
      ),
    ).toBeLessThan(0);
    expect(
      latestTableProps.customComparator[ProjectTableField.MEMORY_ALLOCATION](
        baseProjects[0],
        baseProjects[1],
      ),
    ).toBeLessThan(0);
  });

  it('does not call delete mutation when confirming without target project', () => {
    const mutateSpy = vi.fn();
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: mutateSpy,
    }));

    render(<ProjectTable projects={baseProjects as any} />);
    fireEvent.click(screen.getByText('confirm-delete'));
    expect(mutateSpy).not.toHaveBeenCalled();
  });
});
