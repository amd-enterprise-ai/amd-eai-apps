// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';

import ClustersPage from '@/pages/clusters';
import { ClusterStatus } from '@/types/enums/cluster-status';
import {
  ClusterTableField,
  PendingClusterTableField,
} from '@/types/enums/cluster-table-fields';

const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockRouterPush = vi.fn();
const mockUseAccessControl = vi.fn();
const mockT = vi.fn((k: string) => k);
const mockWindowOpen = vi.fn();

let lastActiveTableProps: any;
let lastPendingTableProps: any;
let mutationMode: 'success' | 'error' = 'success';

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: mockT }),
}));

vi.mock('next/router', () => ({
  default: { push: (...args: any[]) => mockRouterPush(...args) },
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
  useOverlayState: () => ({
    isOpen: true,
    onOpen: vi.fn(),
    onOpenChange: vi.fn(),
    onClose: vi.fn(),
  }),
}));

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
  ActionsToolbar: ({ onFilterChange, endContent }: any) => (
    <div>
      <button
        data-testid="filter-search-only"
        onClick={() => onFilterChange({ search: ['Name 2'], status: [''] })}
      >
        filter-search-only
      </button>
      <button
        data-testid="filter-status"
        onClick={() =>
          onFilterChange({
            search: [''],
            status: [ClusterStatus.UNHEALTHY],
          })
        }
      >
        filter-status
      </button>
      {/* Render actions slot so connect button branches execute */}
      {endContent}
    </div>
  ),
  ClientSideDataTable: (props: any) => {
    if (props.translationKeyPrefix) {
      lastPendingTableProps = props;
    } else {
      lastActiveTableProps = props;
    }
    return <div>table</div>;
  },
  ConfirmationModal: ({ onConfirm }: any) => (
    <button data-testid="confirm-delete" onClick={onConfirm}>
      confirm-delete
    </button>
  ),
  Accordion: ({ children }: any) => <div>{children}</div>,
  AccordionItem: ({ children }: any) => <div>{children}</div>,
  ActionButton: ({ children, onPress, 'aria-label': ariaLabel }: any) => (
    <button onClick={onPress} aria-label={ariaLabel}>
      {children}
    </button>
  ),
  Tooltip: ({ children }: any) => <div>{children}</div>,
  StatusDisplay: () => <div>status-display</div>,
  Status: () => <div>status</div>,
  DateDisplay: () => <div>date-display</div>,
  NoDataDisplay: () => <div>no-data</div>,
  ClustersStats: () => <div>clusters-stats</div>,
  RelevantDocs: () => <div>docs</div>,
  AirmDocsPage: { CLUSTERS: 'CLUSTERS' },
  airmDocumentationMapping: { CLUSTERS: [] },
}));

vi.mock('@/components/features/clusters', () => ({
  ClustersStats: () => <div>clusters-stats</div>,
  EditCluster: () => <div>edit-cluster</div>,
}));

vi.mock('@/components/features/clusters/ConnectClusterModal', () => ({
  default: () => <div>connect-cluster</div>,
}));

const clusterData = [
  {
    id: '1',
    name: 'Name 1',
    status: ClusterStatus.HEALTHY,
    createdAt: '2025-01-01T00:00:00Z',
    availableNodeCount: 1,
    totalNodeCount: 1,
    allocatedResources: { gpuCount: 1, cpuMilliCores: 1, memoryBytes: 1 },
    gpuAllocationPercentage: 1,
    cpuAllocationPercentage: 1,
    memoryAllocationPercentage: 1,
    workbenchBaseUrl: 'https://example.com',
  },
  {
    id: '2',
    name: 'Name 2',
    status: ClusterStatus.UNHEALTHY,
    createdAt: '2025-01-01T00:00:00Z',
    availableNodeCount: 1,
    totalNodeCount: 1,
    allocatedResources: { gpuCount: 1, cpuMilliCores: 1, memoryBytes: 1 },
    gpuAllocationPercentage: 1,
    cpuAllocationPercentage: 1,
    memoryAllocationPercentage: 1,
    workbenchBaseUrl: 'https://example.com',
  },
] as any;

describe('clusters index logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mutationMode = 'success';
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockT.mockImplementation((k: string) => k);
    lastPendingTableProps = undefined;
    vi.spyOn(window, 'open').mockImplementation(mockWindowOpen);

    mockUseQuery.mockImplementation((cfg: any) => ({
      data:
        cfg.queryKey?.[0] === 'workloads'
          ? { runningWorkloadsCount: 1 }
          : { data: clusterData },
      isFetching: false,
      dataUpdatedAt: 0,
      refetch: vi.fn(),
    }));

    mockUseMutation.mockImplementation((cfg: any) => ({
      isPending: false,
      mutate: () => {
        if (mutationMode === 'success') {
          cfg.onSuccess?.();
        } else {
          cfg.onError?.(new Error('delete failed'));
        }
      },
    }));
  });

  it('applies search filter and ignores empty status selection', async () => {
    render(
      <ClustersPage
        clusters={{ data: clusterData } as any}
        workloadsStats={{ runningWorkloadsCount: 1 } as any}
      />,
    );

    fireEvent.click(screen.getByTestId('filter-search-only'));

    expect(lastActiveTableProps.data).toHaveLength(1);
    expect(lastActiveTableProps.data[0].id).toBe('2');
  });

  it('applies exact status filtering when status is selected', async () => {
    render(
      <ClustersPage
        clusters={{ data: clusterData } as any}
        workloadsStats={{ runningWorkloadsCount: 1 } as any}
      />,
    );

    fireEvent.click(screen.getByTestId('filter-status'));

    expect(lastActiveTableProps.data).toHaveLength(1);
    expect(lastActiveTableProps.data[0].status).toBe(ClusterStatus.UNHEALTHY);
  });

  it('uses cancel/delete notification keys across mutation outcomes', async () => {
    render(
      <ClustersPage
        clusters={
          {
            data: [{ ...clusterData[0], name: '' }, clusterData[1]],
          } as any
        }
        workloadsStats={{ runningWorkloadsCount: 1 } as any}
      />,
    );

    await act(async () => {
      const deleteUnnamed = lastActiveTableProps.rowActions.find(
        (a: any) => a.key === 'delete',
      );
      deleteUnnamed.onPress({ ...clusterData[0], name: '' });
    });

    fireEvent.click(screen.getByTestId('confirm-delete'));
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'list.actions.cancel.notification.success',
    );
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['clusters'],
    });

    await act(async () => {
      const deleteNamedSuccess = lastActiveTableProps.rowActions.find(
        (a: any) => a.key === 'delete',
      );
      deleteNamedSuccess.onPress(clusterData[1]);
    });

    fireEvent.click(screen.getByTestId('confirm-delete'));
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'list.actions.delete.notification.success',
    );

    mutationMode = 'error';
    await act(async () => {
      const deleteNamed = lastActiveTableProps.rowActions.find(
        (a: any) => a.key === 'delete',
      );
      deleteNamed.onPress(clusterData[1]);
    });

    fireEvent.click(screen.getByTestId('confirm-delete'));
    expect(mockToastError).toHaveBeenCalledWith(
      'list.actions.delete.notification.error',
      expect.any(Error),
    );

    await act(async () => {
      const deleteUnnamedError = lastActiveTableProps.rowActions.find(
        (a: any) => a.key === 'delete',
      );
      deleteUnnamedError.onPress({ ...clusterData[0], name: '' });
    });

    fireEvent.click(screen.getByTestId('confirm-delete'));
    expect(mockToastError).toHaveBeenCalledWith(
      'list.actions.cancel.notification.error',
      expect.any(Error),
    );
  });

  it('covers table comparators, pending renderers, and invalid AIWB URL branch', () => {
    mockUseQuery.mockImplementation((cfg: any) => ({
      data:
        cfg.queryKey?.[0] === 'workloads'
          ? { runningWorkloadsCount: 1 }
          : cfg.initialData,
      isFetching: false,
      dataUpdatedAt: 0,
      refetch: vi.fn(),
    }));

    render(
      <ClustersPage
        clusters={
          {
            data: [
              { ...clusterData[0], status: ClusterStatus.HEALTHY },
              {
                ...clusterData[1],
                status: ClusterStatus.VERIFYING,
                createdAt: '',
              },
            ],
          } as any
        }
        workloadsStats={{ runningWorkloadsCount: 1 } as any}
      />,
    );

    const moreAllocated = {
      ...clusterData[0],
      availableNodeCount: 8,
      allocatedResources: {
        gpuCount: 8,
        cpuMilliCores: 8000,
        memoryBytes: 8000,
      },
    };
    const lessAllocated = {
      ...clusterData[1],
      availableNodeCount: 2,
      allocatedResources: {
        gpuCount: 2,
        cpuMilliCores: 2000,
        memoryBytes: 2000,
      },
    };
    expect(
      lastActiveTableProps.customComparator[ClusterTableField.NODES](
        moreAllocated,
        lessAllocated,
      ),
    ).toBeGreaterThan(0);
    expect(
      lastActiveTableProps.customComparator[ClusterTableField.GPU_ALLOCATION](
        moreAllocated,
        lessAllocated,
      ),
    ).toBeGreaterThan(0);
    expect(
      lastActiveTableProps.customComparator[ClusterTableField.CPU_ALLOCATION](
        moreAllocated,
        lessAllocated,
      ),
    ).toBeGreaterThan(0);
    expect(
      lastActiveTableProps.customComparator[
        ClusterTableField.MEMORY_ALLOCATION
      ](moreAllocated, lessAllocated),
    ).toBeGreaterThan(0);

    const earlierRequested = {
      ...clusterData[0],
      createdAt: '2024-01-01T00:00:00Z',
    };
    const laterRequested = {
      ...clusterData[1],
      createdAt: '2025-06-01T00:00:00Z',
    };
    expect(
      lastPendingTableProps.customComparator[
        PendingClusterTableField.REQUESTED_AT
      ](earlierRequested, laterRequested),
    ).toBeLessThan(0);

    const emptyCreatedAtNode = lastPendingTableProps.customRenderers[
      PendingClusterTableField.REQUESTED_AT
    ]({ ...clusterData[1], createdAt: '' });
    render(<div data-testid="empty-created-at">{emptyCreatedAtNode}</div>);
    expect(screen.getByTestId('empty-created-at')).toHaveTextContent('no-data');

    const viewAction = lastActiveTableProps.rowActions.find(
      (a: any) => a.key === 'viewInAiwb',
    );
    viewAction.onPress({ ...clusterData[0], workbenchBaseUrl: 'ftp://bad' });
    expect(mockWindowOpen).not.toHaveBeenCalled();

    const pendingDelete = lastPendingTableProps.rowActions.find(
      (a: any) => a.key === 'delete',
    );
    act(() => {
      pendingDelete.onPress({
        ...clusterData[1],
        status: ClusterStatus.VERIFYING,
      });
    });
    act(() => {
      fireEvent.click(screen.getByTestId('confirm-delete'));
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'list.actions.delete.notification.success',
    );
  });

  it('uses empty table data when cluster query payload is missing', () => {
    let reads = 0;
    mockUseQuery.mockImplementation((cfg: any) => {
      if (cfg.queryKey?.[0] === 'workloads') {
        return { data: { runningWorkloadsCount: 1 } };
      }
      return {
        data: {
          get data() {
            reads += 1;
            return reads === 1 ? clusterData : undefined;
          },
        },
        isFetching: false,
        dataUpdatedAt: 0,
        refetch: vi.fn(),
      };
    });

    render(
      <ClustersPage
        clusters={{ data: clusterData } as any}
        workloadsStats={{ runningWorkloadsCount: 1 } as any}
      />,
    );

    expect(lastActiveTableProps.data).toEqual([]);
  });
});
