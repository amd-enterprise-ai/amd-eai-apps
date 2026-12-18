// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import { ProjectStoragesTable } from '@/components/features/projects/ProjectStoragesTable';
import {
  ProjectStorageStatus,
  StoragesTableField,
} from '@/types/enums/storages';

const mockUseAccessControl = vi.fn();
let tableProps: any;
let statusDisplayProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    getFilteredData: (data: any) => data,
    displayTimestamp: () => 'formatted-created-at',
  };
});

vi.mock('@/utils/project-storage-status-variants', () => ({
  getProjectStorageStatusVariants: () => ({}),
}));

vi.mock('@amdenterpriseai/components', () => ({
  Chip: ({ children }: any) => <span>{children}</span>,
  StatusError: ({ statusReason }: any) => <span>{statusReason}</span>,
  StatusDisplay: (props: any) => {
    statusDisplayProps = props;
    return <span>{props.type}</span>;
  },
  ClientSideDataTable: (props: any) => {
    tableProps = props;
    return <div>project-storages-table</div>;
  },
}));

describe('ProjectStoragesTable logic coverage', () => {
  const failedStorage = {
    id: 'ps-1',
    storage: { id: 's-1', name: 'Storage A', type: 'S3' },
    scope: 'ORGANIZATION',
    createdAt: '2026-01-01T00:00:00.000Z',
    createdBy: 'creator-a',
    status: ProjectStorageStatus.FAILED,
    statusReason: 'sync failed',
  } as any;

  const syncedStorage = {
    id: 'ps-2',
    storage: { id: 's-2', name: 'Storage B', type: 'S3' },
    scope: 'PROJECT',
    createdAt: '2026-01-02T00:00:00.000Z',
    createdBy: 'creator-b',
    status: ProjectStorageStatus.SYNCED,
    statusReason: '',
  } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    tableProps = undefined;
    statusDisplayProps = undefined;
  });

  it('covers status additionalProps, renderers, and comparators', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    render(
      <ProjectStoragesTable
        projectStorages={[failedStorage, syncedStorage]}
        actions={[{ key: 'delete', label: 'Delete', onPress: vi.fn() } as any]}
        isLoading={false}
      />,
    );

    const failedStatusNode =
      tableProps.customRenderers[StoragesTableField.STATUS](failedStorage);
    const failedStatusRender = render(<>{failedStatusNode}</>);
    expect(statusDisplayProps.additionalProps).toBeTruthy();

    statusDisplayProps = undefined;
    failedStatusRender.unmount();
    const syncedStatusNode =
      tableProps.customRenderers[StoragesTableField.STATUS](syncedStorage);
    render(<>{syncedStatusNode}</>);
    expect(statusDisplayProps.additionalProps).toBeUndefined();

    expect(
      tableProps.customRenderers[StoragesTableField.CREATED_AT](failedStorage),
    ).toBe('formatted-created-at');
    expect(
      tableProps.customRenderers[StoragesTableField.CREATED_BY](failedStorage),
    ).toBe('creator-a');
    expect(
      tableProps.customRenderers[StoragesTableField.SCOPE](syncedStorage),
    ).toBe('storageScope.PROJECT');

    expect(
      tableProps.customComparator[StoragesTableField.NAME](
        failedStorage,
        syncedStorage,
      ),
    ).toBeLessThan(0);
    expect(
      tableProps.customComparator[StoragesTableField.TYPE](
        failedStorage,
        syncedStorage,
      ),
    ).toBe(0);
  });

  it('covers non-admin rowActions branch', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(
      <ProjectStoragesTable
        projectStorages={[failedStorage]}
        actions={[{ key: 'delete', label: 'Delete', onPress: vi.fn() } as any]}
        isLoading={false}
      />,
    );
    expect(tableProps.rowActions).toBeUndefined();
  });
});
