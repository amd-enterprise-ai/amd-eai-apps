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

import { ClusterWorkloadsTable } from '@/components/features/clusters/ClusterWorkloadsTable';
import { ClusterWorkloadsTableField } from '@/types/enums/cluster-workloads-table-field';
import { WorkloadStatus } from '@/types/enums/workloads';
import wrapper from '@/__tests__/ProviderWrapper';

const mockRouterPush = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockConvertToServerSideFilterParams = vi.fn();
const mockDeleteMutate = vi.fn();
const mockRefetch = vi.fn();
const mockSetWorkloadSelected = vi.fn();
const mockOpenDeleteModal = vi.fn();

let mutationMode: 'success' | 'error' = 'success';
let lastToolbarProps: any;
let lastTableProps: any;
let lastDeleteModalProps: any;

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
      onOpen: mockOpenDeleteModal,
      onOpenChange: vi.fn(),
    }),
  };
});

vi.mock('@/services/app', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/app')>();
  return {
    ...actual,
    fetchClusterWorkloadsMetrics: vi.fn(() =>
      Promise.resolve({
        data: [
          {
            id: 'w1',
            displayName: 'Workload 1',
            createdBy: 'dev@example.com',
            createdAt: '2025-01-01T00:00:00.000Z',
            status: WorkloadStatus.RUNNING,
            projectId: 'p1',
            type: 'INFERENCE',
            gpuCount: 1,
            vram: 1024,
          },
          {
            id: 'w2',
            displayName: 'Workload 2',
            createdBy: 'dev@example.com',
            createdAt: undefined,
            status: WorkloadStatus.DELETED,
            projectId: 'missing',
            type: 'CUSTOM',
            gpuCount: 2,
            vram: 2048,
          },
        ],
        pagination: { total: 2 },
      }),
    ),
    getClusterProjects: vi.fn(() =>
      Promise.resolve({ data: [{ id: 'p1', name: 'Project One' }] }),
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
        <div>
          <button
            data-testid="filter-change"
            onClick={() => props.onFilterChange({ search: ['Workload'] })}
          >
            filter-change
          </button>
          <button data-testid="refresh" onClick={() => props.onRefresh()}>
            refresh
          </button>
        </div>
      );
    },
    ServerSideDataTable: (props: any) => {
      lastTableProps = props;
      return <div>table</div>;
    },
  };
});

vi.mock('@/components/features/workloads/DeleteWorkloadModal', () => ({
  default: (props: any) => {
    lastDeleteModalProps = props;
    return (
      <button
        data-testid="confirm-delete"
        onClick={() => props.onConfirmAction(props.workload?.id)}
      >
        confirm-delete
      </button>
    );
  },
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

describe('ClusterWorkloadsTable logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mutationMode = 'success';
    mockConvertToServerSideFilterParams.mockReturnValue([
      { fields: ['displayName'], values: ['Workload'] },
    ]);
  });

  it('executes filter mapping, row actions, row press, and delete success flow', async () => {
    render(<ClusterWorkloadsTable clusterId="c1" />, { wrapper });

    await waitFor(() => {
      expect(lastTableProps?.data?.length).toBe(2);
    });

    fireEvent.click(screen.getByTestId('filter-change'));
    await waitFor(() => {
      expect(lastTableProps.filters).toEqual([
        { fields: ['displayName'], values: ['Workload'] },
      ]);
    });
    lastTableProps.handleDataRequest({
      pagination: { pageIndex: 2, pageSize: 25 },
      sortBy: [{ field: 'createdAt', direction: 'desc' }],
    });

    const rowActions = lastTableProps.rowActions(lastTableProps.data[0]);
    const viewProjectAction = rowActions.find(
      (a: any) => a.key === 'view-project',
    );
    const deleteAction = rowActions.find((a: any) => a.key === 'delete');

    viewProjectAction.onPress();
    expect(mockRouterPush).toHaveBeenCalledWith('/projects/p1');

    act(() => {
      deleteAction.onPress(lastTableProps.data[0]);
    });
    expect(mockOpenDeleteModal).toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('confirm-delete'));

    expect(mockDeleteMutate).toHaveBeenCalledWith('w1');
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['cluster', 'workloads'],
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'list.workloads.actions.delete.notification.success',
    );

    lastTableProps.onRowPressed('w1');
    expect(mockRouterPush).toHaveBeenCalledWith('/workloads/w1');
  });

  it('covers fallback renderers and delete error flow', async () => {
    mutationMode = 'error';
    render(<ClusterWorkloadsTable clusterId="c1" />, { wrapper });

    await waitFor(() => {
      expect(lastTableProps?.customRenderers).toBeTruthy();
    });

    const createdAtRenderer =
      lastTableProps.customRenderers[ClusterWorkloadsTableField.CREATED_AT];
    const projectRenderer =
      lastTableProps.customRenderers[ClusterWorkloadsTableField.PROJECT];
    const typeRenderer =
      lastTableProps.customRenderers[ClusterWorkloadsTableField.TYPE];

    expect(createdAtRenderer({ createdAt: undefined })).toBe('-');
    expect(projectRenderer({ project: undefined })).toBe('-');
    expect(typeRenderer({ type: undefined }).props.type).toBe(
      'common:error.misc.unknownEntity',
    );

    fireEvent.click(screen.getByTestId('confirm-delete'));
    expect(mockToastError).toHaveBeenCalledWith(
      'list.workloads.actions.delete.notification.error',
      expect.any(Error),
    );
    expect(lastDeleteModalProps.workload).toBeUndefined();
  });
});
