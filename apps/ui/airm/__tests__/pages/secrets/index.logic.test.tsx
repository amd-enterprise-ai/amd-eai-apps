// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import SecretsPage, { getServerSideProps } from '@/pages/secrets';
import { DEFAULT_REFETCH_INTERVAL_FOR_PENDING_DATA } from '@amdenterpriseai/utils/app';
import { ProjectStatus } from '@/types/enums/projects';

const mockUseQuery = vi.fn();
const mockDoesStorageDataNeedToBeRefreshed = vi.fn();
const mockDoesSecretDataNeedToBeRefreshed = vi.fn();
const mockRefetchSecrets = vi.fn();
const mockGetServerSession = vi.fn();
const mockGetSecrets = vi.fn();
const mockGetProjects = vi.fn();
const mockGetStorages = vi.fn();
const mockServerSideTranslations = vi.fn();

let lastSecretsFilterProps: any;
let lastSecretsTableProps: any;
let lastAddSecretProps: any;
let lastAssignSecretProps: any;
let storagesRefetchInterval: any;
let secretsRefetchInterval: any;
let lastDeleteDisabledResult: any;
let storagesQueryData: any[];

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('next-auth', () => ({
  getServerSession: (...args: any[]) => mockGetServerSession(...args),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: (...args: any[]) =>
    mockServerSideTranslations(...args),
}));

vi.mock('@/services/server', () => ({
  getSecrets: (...args: any[]) => mockGetSecrets(...args),
  getProjects: (...args: any[]) => mockGetProjects(...args),
  getStorages: (...args: any[]) => mockGetStorages(...args),
}));

vi.mock('@/utils/storages', () => ({
  doesStorageDataNeedToBeRefreshed: (...args: any[]) =>
    mockDoesStorageDataNeedToBeRefreshed(...args),
}));

vi.mock('@/utils/secrets', () => ({
  doesSecretDataNeedToBeRefreshed: (...args: any[]) =>
    mockDoesSecretDataNeedToBeRefreshed(...args),
  isSecretActioning: () => false,
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({
    isOpen: false,
    onOpenChange: vi.fn(),
    onClose: vi.fn(),
  }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({ children, onPress }: any) => (
    <button onClick={onPress}>{children}</button>
  ),
  AirmDocsPage: { SECRETS: 'SECRETS' },
  airmDocumentationMapping: { SECRETS: [] },
  RelevantDocs: () => <div>relevant-docs</div>,
}));

vi.mock('@/components/features/secrets', () => ({
  SecretsFilter: (props: any) => {
    lastSecretsFilterProps = props;
    return (
      <div>
        <button onClick={() => props.onFilterChange({ search: [''] })}>
          trigger-empty-search
        </button>
        <button
          onClick={() =>
            props.onFilterChange({
              type: ['kubernetes'],
              scope: ['organization'],
            })
          }
        >
          trigger-type-scope
        </button>
        <button onClick={() => props.onRefresh()}>trigger-refresh</button>
        {props.actionButton}
      </div>
    );
  },
  SecretsTable: (props: any) => {
    lastSecretsTableProps = props;
    return (
      <div>
        <button
          onClick={() => {
            lastDeleteDisabledResult = props.actions[1].isDisabled({
              id: 's1',
              scope: 'organization',
              projectSecrets: [],
            });
          }}
        >
          trigger-delete-disabled
        </button>
        secrets-table
      </div>
    );
  },
  AddSecret: (props: any) => {
    lastAddSecretProps = props;
    return <div>add-secret</div>;
  },
  AssignSecret: (props: any) => {
    lastAssignSecretProps = props;
    return <div>assign-secret</div>;
  },
}));

vi.mock('@/components/features/secrets/DeleteSecretModal', () => ({
  default: () => <div>delete-secret-modal</div>,
}));

describe('secrets page logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastSecretsFilterProps = undefined;
    lastSecretsTableProps = undefined;
    lastAddSecretProps = undefined;
    lastAssignSecretProps = undefined;
    storagesRefetchInterval = undefined;
    secretsRefetchInterval = undefined;
    lastDeleteDisabledResult = undefined;
    storagesQueryData = [];

    mockDoesStorageDataNeedToBeRefreshed.mockReturnValue(false);
    mockDoesSecretDataNeedToBeRefreshed.mockReturnValue(false);
    mockServerSideTranslations.mockResolvedValue({ i18n: true });
    mockGetServerSession.mockResolvedValue({ accessToken: 'token' });
    mockGetSecrets.mockResolvedValue({ data: [] });
    mockGetProjects.mockResolvedValue({ data: [] });
    mockGetStorages.mockResolvedValue({ data: [] });

    mockUseQuery.mockImplementation((cfg: any) => {
      const key = Array.isArray(cfg.queryKey) ? cfg.queryKey[0] : cfg.queryKey;
      if (key === 'storages') {
        storagesRefetchInterval = cfg.refetchInterval;
        return { data: { data: storagesQueryData } };
      }
      if (key === 'secrets') {
        secretsRefetchInterval = cfg.refetchInterval;
        return {
          data: {
            data: [{ id: 's1', scope: 'organization', projectSecrets: [] }],
          },
          isLoading: false,
          refetch: mockRefetchSecrets,
        };
      }
      return { data: cfg.initialData };
    });
  });

  it('applies type/scope filters and ignores empty search filter', async () => {
    render(
      <SecretsPage
        projects={[{ id: 'p1', status: ProjectStatus.READY } as any]}
        secrets={{ data: [] } as any}
        storages={{ data: [] } as any}
      />,
    );

    fireEvent.click(screen.getByText('trigger-type-scope'));
    await waitFor(() => {
      expect(lastSecretsTableProps.filters).toEqual([
        { field: 'type', values: ['kubernetes'] },
        { field: 'scope', values: ['organization'] },
      ]);
    });

    fireEvent.click(screen.getByText('trigger-empty-search'));
    await waitFor(() => {
      expect(lastSecretsTableProps.filters).toEqual([]);
    });
  });

  it('covers storages and secrets refetch interval branches', () => {
    render(
      <SecretsPage
        projects={[{ id: 'p1', status: ProjectStatus.READY } as any]}
        secrets={{ data: [] } as any}
        storages={{ data: [] } as any}
      />,
    );

    expect(
      storagesRefetchInterval({
        state: { data: undefined },
      }),
    ).toBe(DEFAULT_REFETCH_INTERVAL_FOR_PENDING_DATA);

    mockDoesStorageDataNeedToBeRefreshed.mockReturnValue(true);
    expect(
      storagesRefetchInterval({
        state: { data: { data: [] } },
      }),
    ).toBe(DEFAULT_REFETCH_INTERVAL_FOR_PENDING_DATA);

    mockDoesStorageDataNeedToBeRefreshed.mockReturnValue(false);
    expect(
      storagesRefetchInterval({
        state: { data: { data: [] } },
      }),
    ).toBe(false);

    expect(
      secretsRefetchInterval({
        state: { data: undefined },
      }),
    ).toBe(DEFAULT_REFETCH_INTERVAL_FOR_PENDING_DATA);
  });

  it('executes delete-disabled callback logic for storage attachment checks', () => {
    storagesQueryData = [{ id: 'st1', secretId: 's1' }];
    render(
      <SecretsPage
        projects={[{ id: 'p1', status: ProjectStatus.READY } as any]}
        secrets={{ data: [] } as any}
        storages={{ data: [{ id: 'st1', secretId: 's1' }] } as any}
      />,
    );

    fireEvent.click(screen.getByText('trigger-delete-disabled'));
    expect(lastDeleteDisabledResult).toBe(true);
  });

  it('falls back to empty projects array in server props when projects result is undefined', async () => {
    mockGetProjects.mockResolvedValue(undefined);
    mockGetSecrets.mockResolvedValue({ data: [{ id: 's1' }] });
    mockGetStorages.mockResolvedValue({ data: [{ id: 'st1' }] });

    const result = await getServerSideProps({
      req: {},
      res: {},
      locale: 'en',
    });

    expect(result).toEqual({
      props: {
        i18n: true,
        projects: [],
        secrets: { data: [{ id: 's1' }] },
        storages: { data: [{ id: 'st1' }] },
      },
    });
  });
});
