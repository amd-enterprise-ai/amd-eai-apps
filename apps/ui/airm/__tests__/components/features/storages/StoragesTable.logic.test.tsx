// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen, within } from '@testing-library/react';

import StoragesTable from '@/components/features/storages/StoragesTable';
import { StorageStatus, StorageType } from '@/types/enums/storages';

let lastTableProps: any;
const mockStatusDisplay = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ClientSideDataTable: (props: any) => {
    lastTableProps = props;
    return <div>storages-table</div>;
  },
  DateDisplay: ({ date }: any) => <div>{date}</div>,
  NoDataDisplay: () => <div>no-data</div>,
  Tooltip: ({ children }: any) => <div>{children}</div>,
  StatusError: ({ statusReason }: any) => <div>{statusReason}</div>,
  StatusDisplay: (props: any) => {
    mockStatusDisplay(props);
    return <div>{String(props.type)}</div>;
  },
}));

describe('StoragesTable logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastTableProps = undefined;
  });

  it('covers status and assigned-to renderer branches', () => {
    render(<StoragesTable storages={[]} isStoragesLoading={false} />);
    const renderers = lastTableProps.customRenderers;

    const unassigned = renderers.status({
      status: StorageStatus.UNASSIGNED,
      projectStorages: [],
      statusReason: null,
    });
    render(<>{unassigned}</>);
    expect(screen.getByText('no-data')).toBeInTheDocument();

    const failedStatus = renderers.status({
      status: StorageStatus.FAILED,
      statusReason: 'storage failed',
      projectStorages: [{ project: { name: 'p1' }, statusReason: 'p1 failed' }],
    });
    render(<>{failedStatus}</>);
    expect(mockStatusDisplay).toHaveBeenCalledWith(
      expect.objectContaining({
        type: StorageStatus.FAILED,
        additionalProps: expect.objectContaining({
          isClickable: true,
        }),
      }),
    );

    const readyStatus = renderers.status({
      status: StorageStatus.SYNCED,
      statusReason: null,
      projectStorages: [],
    });
    render(<>{readyStatus}</>);
    expect(mockStatusDisplay).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: StorageStatus.SYNCED,
        additionalProps: undefined,
      }),
    );

    const deleteFailedNoDetails = renderers.status({
      status: StorageStatus.DELETE_FAILED,
      statusReason: null,
      projectStorages: [{ project: { name: 'p1' }, statusReason: null }],
    });
    render(<>{deleteFailedNoDetails}</>);
    expect(mockStatusDisplay).toHaveBeenCalledWith(
      expect.objectContaining({
        type: StorageStatus.DELETE_FAILED,
        additionalProps: undefined,
      }),
    );

    const syncedErrorWithDetails = renderers.status({
      status: StorageStatus.SYNCED_ERROR,
      statusReason: 'sync error',
      projectStorages: [
        { project: { name: 'p1' }, statusReason: 'p1 sync error' },
      ],
    });
    render(<>{syncedErrorWithDetails}</>);
    expect(mockStatusDisplay).toHaveBeenCalledWith(
      expect.objectContaining({
        type: StorageStatus.SYNCED_ERROR,
        additionalProps: expect.objectContaining({ isClickable: true }),
      }),
    );

    const failedWithUndefinedProjectReason = renderers.status({
      status: StorageStatus.FAILED,
      statusReason: 'parent failed',
      projectStorages: [{ project: { name: 'p2' }, statusReason: undefined }],
    });
    render(<>{failedWithUndefinedProjectReason}</>);
    expect(mockStatusDisplay).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: StorageStatus.FAILED,
        additionalProps: expect.objectContaining({ isClickable: true }),
      }),
    );
    expect(
      mockStatusDisplay.mock.lastCall?.[0].additionalProps.helpContent.props,
    ).toEqual({
      statusReason: 'parent failed',
      secondaryStatusReasons: [{ key: 'p2', description: '' }],
    });

    const singleAssigned = renderers.assignedTo({
      projectStorages: [{ id: 'ps1', project: { name: 'proj-a' } }],
    });
    render(<>{singleAssigned}</>);
    expect(screen.getByText('proj-a')).toBeInTheDocument();

    const multiAssigned = renderers.assignedTo({
      projectStorages: [
        { id: 'ps1', project: { name: 'proj-a' } },
        { id: 'ps2', project: { name: 'proj-b' } },
      ],
    });
    render(<>{multiAssigned}</>);
    expect(screen.getByText('2 projects')).toBeInTheDocument();

    const noneAssigned = renderers.assignedTo({ projectStorages: [] });
    const { container: noneAssignedContainer } = render(<>{noneAssigned}</>);
    expect(
      within(noneAssignedContainer).getByText('no-data'),
    ).toBeInTheDocument();
  });

  it('covers simple field renderers and table props wiring', () => {
    const actions = [{ key: 'delete', label: 'Delete', onPress: vi.fn() }];
    render(
      <StoragesTable
        storages={[
          {
            id: 's1',
            name: 'Storage 1',
            type: StorageType.S3,
            scope: 'ORGANIZATION',
            createdBy: 'user@example.com',
            createdAt: '2025-01-01T00:00:00Z',
            projectStorages: [],
            status: StorageStatus.SYNCED,
            statusReason: null,
          } as any,
        ]}
        isStoragesLoading
        actions={actions as any}
      />,
    );

    expect(lastTableProps.defaultSortByField).toBe('name');
    expect(lastTableProps.rowActions).toBe(actions);
    expect(lastTableProps.isLoading).toBe(true);

    const renderers = lastTableProps.customRenderers;
    expect(renderers.name({ name: 'Storage X' }).props.children).toBe(
      'Storage X',
    );
    expect(renderers.type({ type: StorageType.S3 }).props.children).toBe(
      'storageType.S3',
    );
    expect(renderers.scope({ scope: 'PROJECT' })).toBe('storageScope.PROJECT');
    expect(renderers.createdBy({ createdBy: 'owner' }).props.children).toBe(
      'owner',
    );
  });
});
