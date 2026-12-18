// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen, within } from '@testing-library/react';

import SecretsTable from '@/components/features/secrets/SecretsTable';
import { SecretScope, SecretStatus, SecretType } from '@/types/enums/secrets';

let lastTableProps: any;
const mockStatusDisplay = vi.fn();
const mockGetFilteredData = vi.fn((data, _filters) => data);

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/utils/app', () => ({
  getFilteredData: (data: unknown, filters: unknown) =>
    mockGetFilteredData(data, filters),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ClientSideDataTable: (props: any) => {
    lastTableProps = props;
    return <div>secrets-table</div>;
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

vi.mock('@/components/features/secrets/SecretProjectAssignedTo', () => ({
  default: ({ secret }: any) => <div>{secret.name}</div>,
}));

describe('SecretsTable logic', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastTableProps = undefined;
  });

  it('covers status/useCase branches and passes row actions', () => {
    const actions = [{ key: 'delete', label: 'Delete', onPress: vi.fn() }];
    render(
      <SecretsTable
        secrets={[]}
        isSecretsLoading
        actions={actions as any}
        filters={[{ field: 'name', values: ['alpha'] }] as any}
      />,
    );
    expect(mockGetFilteredData).toHaveBeenCalled();
    expect(lastTableProps.rowActions).toBe(actions);
    expect(lastTableProps.isLoading).toBe(true);

    const renderers = lastTableProps.customRenderers;

    const unassigned = renderers.status({
      status: SecretStatus.UNASSIGNED,
      statusReason: null,
      projectSecrets: [],
    });
    render(<>{unassigned}</>);
    expect(screen.getByText('no-data')).toBeInTheDocument();

    const failedWithSecondary = renderers.status({
      status: SecretStatus.FAILED,
      statusReason: null,
      projectSecrets: [
        { statusReason: 'proj failed', project: { name: 'p1' } },
      ],
    });
    render(<>{failedWithSecondary}</>);
    expect(mockStatusDisplay).toHaveBeenCalledWith(
      expect.objectContaining({
        type: SecretStatus.FAILED,
        additionalProps: expect.objectContaining({ isClickable: true }),
      }),
    );

    const deleteFailedWithStatusReason = renderers.status({
      status: SecretStatus.DELETE_FAILED,
      statusReason: 'delete failed',
      projectSecrets: [],
    });
    render(<>{deleteFailedWithStatusReason}</>);
    expect(mockStatusDisplay).toHaveBeenCalledWith(
      expect.objectContaining({
        type: SecretStatus.DELETE_FAILED,
        additionalProps: expect.objectContaining({ isClickable: true }),
      }),
    );

    const syncedErrorWithoutReason = renderers.status({
      status: SecretStatus.SYNCED_ERROR,
      statusReason: null,
      projectSecrets: [],
    });
    render(<>{syncedErrorWithoutReason}</>);
    expect(mockStatusDisplay).toHaveBeenCalledWith(
      expect.objectContaining({
        type: SecretStatus.SYNCED_ERROR,
        additionalProps: undefined,
      }),
    );

    const failedWithUndefinedProjectReason = renderers.status({
      status: SecretStatus.FAILED,
      statusReason: 'top-level failed',
      projectSecrets: [{ statusReason: undefined, project: { name: 'p2' } }],
    });
    render(<>{failedWithUndefinedProjectReason}</>);
    expect(mockStatusDisplay).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: SecretStatus.FAILED,
        additionalProps: expect.objectContaining({ isClickable: true }),
      }),
    );
    expect(
      mockStatusDisplay.mock.lastCall?.[0].additionalProps.helpContent.props,
    ).toEqual({
      statusReason: 'top-level failed',
      secondaryStatusReasons: [{ key: 'p2', description: '' }],
    });

    const syncedStatus = renderers.status({
      status: SecretStatus.SYNCED,
      statusReason: null,
      projectSecrets: [],
    });
    render(<>{syncedStatus}</>);
    expect(mockStatusDisplay).toHaveBeenLastCalledWith(
      expect.objectContaining({
        type: SecretStatus.SYNCED,
        additionalProps: undefined,
      }),
    );

    const withUseCase = renderers.useCase({ useCase: 'S3' });
    render(<>{withUseCase}</>);
    expect(screen.getByText('useCase.S3')).toBeInTheDocument();

    const noUseCase = renderers.useCase({ useCase: undefined });
    const { container: noUseCaseContainer } = render(<>{noUseCase}</>);
    expect(within(noUseCaseContainer).getByText('no-data')).toBeInTheDocument();
  });

  it('covers simple renderers and default table values', () => {
    render(<SecretsTable secrets={[]} isSecretsLoading={false} />);
    const renderers = lastTableProps.customRenderers;

    expect(renderers.scope({ scope: SecretScope.ORGANIZATION })).toBe(
      'secretScope.Organization',
    );
    expect(
      renderers.type({ type: SecretType.EXTERNAL_SECRET }).props.children,
    ).toBe('secretType.ExternalSecret');
    expect(
      renderers.name({ name: 'a-secret' }).props.children.props.children,
    ).toBe('a-secret');
    expect(lastTableProps.defaultSortByField).toBe('name');
  });
});
