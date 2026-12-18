// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, render, waitFor } from '@testing-library/react';

import StoragesPage from '@/pages/storages';
import { ProjectStatus } from '@/types/enums/projects';
import { SecretScope } from '@/types/enums/secrets';
import {
  ProjectStorageStatus,
  StorageStatus,
  StorageType,
} from '@/types/enums/storages';

const mockFetchStorages = vi.fn();
const mockFetchSecrets = vi.fn();
const mockFetchProjects = vi.fn();
const mockGetFilteredData = vi.fn();
const mockStorageRefreshNeeded = vi.fn();
const mockSecretRefreshNeeded = vi.fn();
const mockProjectRefreshNeeded = vi.fn();

const overlayOpenChangeSpies = [vi.fn(), vi.fn(), vi.fn(), vi.fn()];
const overlayCloseSpies = [vi.fn(), vi.fn(), vi.fn(), vi.fn()];

let useQueryCalls: any[] = [];
let lastStoragesFilterProps: any;
let lastStoragesTableProps: any;
let lastAddS3StorageProps: any;
let lastAddSecretProps: any;
let lastAssignStorageProps: any;
let lastDeleteStorageProps: any;
let lastAddStorageButtonProps: any;
let queryDataOverrides: Record<string, any> | undefined;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/services/app', () => ({
  fetchStorages: (...args: any[]) => mockFetchStorages(...args),
  fetchSecrets: (...args: any[]) => mockFetchSecrets(...args),
  fetchProjects: (...args: any[]) => mockFetchProjects(...args),
}));

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/hooks')>();
  let idx = 0;
  return {
    ...actual,
    useOverlayState: () => {
      const current = idx++ % 4;
      return {
        isOpen: false,
        onOpenChange: overlayOpenChangeSpies[current],
        onClose: overlayCloseSpies[current],
      };
    },
  };
});

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-query')>();
  return {
    ...actual,
    useQuery: (config: any) => {
      useQueryCalls.push(config);
      const key = Array.isArray(config.queryKey)
        ? config.queryKey[0]
        : config.queryKey;
      const overriddenData = queryDataOverrides?.[String(key)];
      return {
        data:
          overriddenData !== undefined ? overriddenData : config.initialData,
        isLoading: false,
        isFetching: false,
        isRefetching: false,
        refetch: vi.fn(),
        dataUpdatedAt: 0,
      };
    },
  };
});

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/app')>();
  return {
    ...actual,
    getFilteredData: (...args: any[]) => mockGetFilteredData(...args),
  };
});

vi.mock('@/utils/storages', () => ({
  doesStorageDataNeedToBeRefreshed: (...args: any[]) =>
    mockStorageRefreshNeeded(...args),
}));
vi.mock('@/utils/secrets', () => ({
  doesSecretDataNeedToBeRefreshed: (...args: any[]) =>
    mockSecretRefreshNeeded(...args),
}));
vi.mock('@/utils/projects', () => ({
  doesProjectDataNeedToBeRefreshed: (...args: any[]) =>
    mockProjectRefreshNeeded(...args),
}));

vi.mock('@/components/features/storages', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/components/features/storages')>();
  return {
    ...actual,
    StoragesFilter: (props: any) => {
      lastStoragesFilterProps = props;
      return <div>{props.actionButton}storages-filter</div>;
    },
    StoragesTable: (props: any) => {
      lastStoragesTableProps = props;
      return <div>storages-table</div>;
    },
    AddS3Storage: (props: any) => {
      lastAddS3StorageProps = props;
      return <div>add-s3-storage</div>;
    },
    AssignStorage: (props: any) => {
      lastAssignStorageProps = props;
      return <div>assign-storage</div>;
    },
    DeleteStorageModal: (props: any) => {
      lastDeleteStorageProps = props;
      return <div>delete-storage</div>;
    },
  };
});

vi.mock('@/components/features/secrets', () => ({
  AddSecret: (props: any) => {
    lastAddSecretProps = props;
    return <div>add-secret</div>;
  },
}));

vi.mock('@/components/features/storages/AddStorageButton', () => ({
  default: (props: any) => {
    lastAddStorageButtonProps = props;
    return <div>add-storage-button</div>;
  },
}));

describe('storages page logic', () => {
  const projects = [
    { id: 'p-ready', status: ProjectStatus.READY },
    { id: 'p-pending', status: ProjectStatus.PENDING },
  ] as any;
  const secrets = [{ id: 'sec-1' }] as any;
  const storages = [
    {
      id: 's-1',
      name: 'Storage One',
      type: StorageType.S3,
      status: StorageStatus.SYNCED,
      projectStorages: [
        {
          status: ProjectStorageStatus.PENDING,
          project: { id: 'p-in-progress' },
        },
      ],
    },
    {
      id: 's-2',
      name: 'Storage Two',
      type: StorageType.S3,
      status: StorageStatus.DELETING,
      projectStorages: [],
    },
  ] as any;

  beforeEach(() => {
    vi.clearAllMocks();
    useQueryCalls = [];
    queryDataOverrides = undefined;
    lastStoragesFilterProps = undefined;
    lastStoragesTableProps = undefined;
    lastAddS3StorageProps = undefined;
    lastAddSecretProps = undefined;
    lastAssignStorageProps = undefined;
    lastDeleteStorageProps = undefined;
    lastAddStorageButtonProps = undefined;
    mockGetFilteredData.mockImplementation((list: any) => list);
    mockStorageRefreshNeeded.mockReturnValue(false);
    mockSecretRefreshNeeded.mockReturnValue(false);
    mockProjectRefreshNeeded.mockReturnValue(false);
  });

  it('covers filter branches and action disable predicates', async () => {
    render(
      <StoragesPage
        projects={projects}
        secrets={secrets}
        storages={storages}
      />,
    );

    await waitFor(() => {
      expect(lastStoragesFilterProps).toBeTruthy();
      expect(lastStoragesTableProps).toBeTruthy();
    });

    act(() => {
      lastStoragesFilterProps.onFilterChange({ search: ['Storage'] });
    });
    expect(mockGetFilteredData).toHaveBeenCalledWith(
      storages,
      expect.arrayContaining([
        expect.objectContaining({
          field: 'name',
          values: ['Storage'],
        }),
      ]),
    );

    mockGetFilteredData.mockClear();
    act(() => {
      lastStoragesFilterProps.onFilterChange({ search: [''] });
    });
    expect(mockGetFilteredData).toHaveBeenCalledWith(storages, []);

    const readyStorage = storages[0];
    const deletingStorage = storages[1];
    const [editAction, deleteAction] = lastStoragesTableProps.actions;
    expect(editAction.isDisabled(readyStorage)).toBe(false);
    expect(editAction.isDisabled(deletingStorage)).toBe(true);
    expect(deleteAction.isDisabled(deletingStorage)).toBe(true);
  });

  it('covers assign/delete modal branches and disabled project id merge', async () => {
    render(
      <StoragesPage
        projects={projects}
        secrets={secrets}
        storages={storages}
      />,
    );

    await waitFor(() => {
      expect(lastStoragesTableProps?.actions).toBeTruthy();
    });

    const [editAction, deleteAction] = lastStoragesTableProps.actions;
    act(() => {
      editAction.onPress(storages[0]);
    });

    await waitFor(() => {
      expect(lastAssignStorageProps).toEqual(
        expect.objectContaining({
          storage: storages[0],
          selectedProjectIds: ['p-in-progress'],
          disabledProjectIds: expect.arrayContaining([
            'p-in-progress',
            'p-pending',
          ]),
        }),
      );
    });

    act(() => {
      deleteAction.onPress(storages[0]);
    });

    await waitFor(() => {
      expect(lastDeleteStorageProps).toEqual(
        expect.objectContaining({
          storage: storages[0],
        }),
      );
    });
  });

  it('covers refetch interval branches and fallback props wiring', async () => {
    mockStorageRefreshNeeded
      .mockReturnValueOnce(true)
      .mockReturnValueOnce(false);
    mockSecretRefreshNeeded
      .mockReturnValueOnce(true)
      .mockReturnValueOnce(false);
    mockProjectRefreshNeeded
      .mockReturnValueOnce(true)
      .mockReturnValueOnce(false);

    render(
      <StoragesPage
        projects={projects}
        secrets={secrets}
        storages={storages}
      />,
    );

    await waitFor(() => {
      expect(useQueryCalls).toHaveLength(3);
    });

    const [storagesQuery, secretsQuery, projectsQuery] = useQueryCalls;
    expect(storagesQuery.refetchInterval({ state: { data: undefined } })).toBe(
      10000,
    );
    expect(
      storagesQuery.refetchInterval({ state: { data: { data: storages } } }),
    ).toBe(10000);
    expect(
      storagesQuery.refetchInterval({ state: { data: { data: storages } } }),
    ).toBe(false);

    expect(secretsQuery.refetchInterval({ state: { data: undefined } })).toBe(
      10000,
    );
    expect(
      secretsQuery.refetchInterval({ state: { data: { data: secrets } } }),
    ).toBe(10000);
    expect(
      secretsQuery.refetchInterval({ state: { data: { data: secrets } } }),
    ).toBe(false);

    expect(projectsQuery.refetchInterval({ state: { data: undefined } })).toBe(
      10000,
    );
    expect(
      projectsQuery.refetchInterval({ state: { data: { data: projects } } }),
    ).toBe(10000);
    expect(
      projectsQuery.refetchInterval({ state: { data: { data: projects } } }),
    ).toBe(false);

    expect(lastAddS3StorageProps).toEqual(
      expect.objectContaining({
        disabledProjectIds: ['p-pending'],
      }),
    );
    expect(lastAddSecretProps).toEqual(
      expect.objectContaining({
        defaultScope: SecretScope.ORGANIZATION,
        scopeSelectDisabled: true,
        projectSelectDisabled: false,
      }),
    );
    expect(
      lastAddStorageButtonProps.storageTypes[StorageType.S3],
    ).toBeInstanceOf(Function);
  });

  it('covers fallback data branches when query data is undefined', async () => {
    queryDataOverrides = {
      storages: null,
      secrets: null,
      projects: null,
    };

    render(
      <StoragesPage
        projects={projects}
        secrets={secrets}
        storages={storages}
      />,
    );

    await waitFor(() => {
      expect(lastStoragesTableProps.storages).toEqual([]);
      expect(lastAddS3StorageProps.secrets).toEqual(secrets);
      expect(lastAddS3StorageProps.projects).toEqual(projects);
      expect(lastAddS3StorageProps.storages).toEqual(storages);
      expect(lastAddSecretProps.secrets).toEqual(secrets);
      expect(lastAddSecretProps.projects).toEqual(projects);
    });

    const [editAction] = lastStoragesTableProps.actions;
    act(() => {
      editAction.onPress(storages[0]);
    });
    await waitFor(() => {
      expect(lastAssignStorageProps.projects).toEqual(projects);
    });
  });

  it('executes secrets query function callback', async () => {
    render(
      <StoragesPage
        projects={projects}
        secrets={secrets}
        storages={storages}
      />,
    );
    await waitFor(() => {
      expect(useQueryCalls).toHaveLength(3);
    });

    const secretsQuery = useQueryCalls.find((q) => q.queryKey[0] === 'secrets');
    await secretsQuery.queryFn();
    expect(mockFetchSecrets).toHaveBeenCalled();
  });
});
