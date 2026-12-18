// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';

import { ProjectWorkloadsTable } from '@/components/features/projects/ProjectWorkloadsTable';
import { ProjectWorkloadsTableField } from '@/types/enums/project-workloads-table-field';
import { WorkloadStatus } from '@/types/enums/workloads';
import wrapper from '@/__tests__/ProviderWrapper';

const mockRouterPush = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockConvertToServerSideFilterParams = vi.fn();
const mockDeleteMutate = vi.fn();

let mutationMode: 'success' | 'error' = 'success';
let lastToolbarProps: any;
let lastTableProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('next/router', () => ({
  default: { push: (...args: any[]) => mockRouterPush(...args) },
}));

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/hooks')>();
  return {
    ...actual,
    useSystemToast: () => ({
      toast: {
        success: mockToastSuccess,
        error: mockToastError,
      },
    }),
    useDebouncedCallback: (cb: any) => cb,
    useOverlayState: () => ({
      isOpen: true,
      onOpen: vi.fn(),
      onOpenChange: vi.fn(),
    }),
  };
});

vi.mock('@/services/app', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/app')>();
  return {
    ...actual,
    fetchProjectWorkloadsMetrics: vi.fn(() =>
      Promise.resolve({
        data: [
          {
            id: 'pw1',
            displayName: 'Project Workload 1',
            createdBy: 'dev@example.com',
            createdAt: '2025-01-01T00:00:00.000Z',
            status: WorkloadStatus.RUNNING,
            type: 'INFERENCE',
            gpuCount: 1,
            vram: 1024,
            runTime: 120,
          },
          {
            id: 'pw2',
            displayName: 'Project Workload 2',
            createdBy: 'dev@example.com',
            createdAt: undefined,
            status: WorkloadStatus.DELETED,
            type: undefined,
            gpuCount: 2,
            vram: 2048,
            runTime: undefined,
          },
        ],
        pagination: { total: 2 },
      }),
    ),
    deleteWorkload: vi.fn(),
  };
});

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-query')>();
  return {
    ...actual,
    useQueryClient: () => ({
      invalidateQueries: mockInvalidateQueries,
    }),
    useMutation: (cfg: any) => ({
      mutate: (...args: any[]) => {
        mockDeleteMutate(...args);
        if (mutationMode === 'success') cfg.onSuccess?.();
        else cfg.onError?.(new Error('delete failed'));
      },
    }),
  };
});

vi.mock('@amdenterpriseai/components', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/components')>();
  return {
    ...actual,
    ActionsToolbar: (props: any) => {
      lastToolbarProps = props;
      return (
        <button
          data-testid="filter-change-project"
          onClick={() =>
            props.onFilterChange({ status: [WorkloadStatus.RUNNING] })
          }
        >
          filter-change-project
        </button>
      );
    },
    ServerSideDataTable: (props: any) => {
      lastTableProps = props;
      return <div>table</div>;
    },
  };
});

vi.mock('@/components/features/workloads/DeleteWorkloadModal', () => ({
  default: (props: any) => (
    <button
      data-testid="confirm-delete-project"
      onClick={() => props.onConfirmAction(props.workload?.id)}
    >
      confirm-delete-project
    </button>
  ),
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/app')>();
  return {
    ...actual,
    convertToServerSideFilterParams: (...args: any[]) =>
      mockConvertToServerSideFilterParams(...args),
  };
});

describe('ProjectWorkloadsTable logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mutationMode = 'success';
    mockConvertToServerSideFilterParams.mockReturnValue([
      { fields: ['status'], values: [WorkloadStatus.RUNNING] },
    ]);
  });

  it('handles default row actions, filter conversion, delete success, and row navigation', async () => {
    render(<ProjectWorkloadsTable projectId="p1" />, { wrapper });

    await waitFor(() => {
      expect(lastTableProps?.data?.length).toBe(2);
    });

    fireEvent.click(screen.getByTestId('filter-change-project'));
    await waitFor(() => {
      expect(lastTableProps.filters).toEqual([
        { fields: ['status'], values: [WorkloadStatus.RUNNING] },
      ]);
    });
    lastTableProps.handleDataRequest({
      pagination: { pageIndex: 1, pageSize: 50 },
      sortBy: [{ field: 'createdAt', direction: 'desc' }],
    });

    const actions = lastTableProps.rowActions(lastTableProps.data[0]);
    const deleteAction = actions.find((a: any) => a.key === 'delete');
    act(() => {
      deleteAction.onPress(lastTableProps.data[0]);
    });

    fireEvent.click(screen.getByTestId('confirm-delete-project'));
    expect(mockDeleteMutate).toHaveBeenCalledWith('pw1');
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['project', 'workloads'],
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'list.workloads.actions.delete.notification.success',
    );

    lastTableProps.onRowPressed('pw1');
    expect(mockRouterPush).toHaveBeenCalledWith('/workloads/pw1');
  });

  it('covers fallback renderers and delete error callback', async () => {
    mutationMode = 'error';
    render(<ProjectWorkloadsTable projectId="p1" />, { wrapper });

    await waitFor(() => {
      expect(lastTableProps?.customRenderers).toBeTruthy();
    });

    const createdAtRenderer =
      lastTableProps.customRenderers[ProjectWorkloadsTableField.CREATED_AT];
    const runTimeRenderer =
      lastTableProps.customRenderers[ProjectWorkloadsTableField.RUN_TIME];
    const typeRenderer =
      lastTableProps.customRenderers[ProjectWorkloadsTableField.TYPE];

    expect(createdAtRenderer({ createdAt: undefined })).toBe('-');
    expect(runTimeRenderer({ runTime: undefined })).toBe('-');
    expect(typeRenderer({ type: undefined }).props.type).toBe(
      'common:error.misc.unknownEntity',
    );

    fireEvent.click(screen.getByTestId('confirm-delete-project'));
    expect(mockToastError).toHaveBeenCalledWith(
      'list.workloads.actions.delete.notification.error',
      expect.any(Error),
    );
  });
});
