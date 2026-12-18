// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';

import { ProjectStorages } from '@/components/features/projects/ProjectStorages';
import { ProjectStatus } from '@/types/enums/projects';

const mockUseAccessControl = vi.fn();
const mockUseQuery = vi.fn();

let lastTableProps: any;
let lastToolbarProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (k: string) => k,
  }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({
    isOpen: false,
    onOpenChange: vi.fn(),
  }),
}));

vi.mock('@/services/app', () => ({
  fetchProjectStorages: vi.fn(),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@/utils/storages', () => ({
  doesProjectStorageDataNeedToBeRefreshed: vi.fn(() => false),
}));

vi.mock('@/utils/projects-status-variants', () => ({
  getProjectStatusVariants: () => ({
    READY: { status: 'ready' },
    PENDING: { status: 'pending' },
  }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionsToolbar: (props: any) => {
    lastToolbarProps = props;
    return (
      <div>
        <button onClick={() => props.onFilterChange({ search: [''] })}>
          blank-search
        </button>
        <button onClick={() => props.onFilterChange({ type: ['S3'] })}>
          type-filter
        </button>
        {props.endContent}
      </div>
    );
  },
  Status: ({ helpContent }: any) => <div>{helpContent}</div>,
  StatusError: ({ statusReason }: any) => <div>{statusReason}</div>,
  Tooltip: ({ children, content }: any) => (
    <div>
      {content}
      {children}
    </div>
  ),
}));

vi.mock('@/components/features/storages', () => ({
  AssignStorageToProject: () => <div>assign-storage</div>,
  DeleteStorageModal: () => <div>delete-storage</div>,
}));

vi.mock('@/components/features/storages/AssignStorageButton', () => ({
  default: () => <button>assign-storage-button</button>,
}));

vi.mock('@/components/features/projects/ProjectStoragesTable', () => ({
  default: (props: any) => {
    lastTableProps = props;
    return <div>project-storages-table</div>;
  },
}));

describe('ProjectStorages logic coverage', () => {
  const project = {
    id: 'project-1',
    name: 'project-1',
    status: ProjectStatus.READY,
    statusReason: '',
    users: [],
    invitedUsers: [],
  } as any;

  const projectStorages = [
    {
      id: 'ps-1',
      storage: { id: 's-1', name: 's3-storage-1', type: 'S3' },
      status: 'SYNCED',
    },
  ] as any;

  beforeEach(() => {
    vi.clearAllMocks();
    lastTableProps = undefined;
    lastToolbarProps = undefined;
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockUseQuery.mockImplementation((cfg: any) => ({
      data: cfg.initialData,
      isLoading: false,
      refetch: vi.fn(),
    }));
  });

  it('covers non-admin branch and status reason help content branch', () => {
    mockUseAccessControl.mockReturnValueOnce({ isAdministrator: false });
    render(
      <ProjectStorages
        project={{ ...project, statusReason: 'pending reason' }}
        storages={[]}
        projectStorages={projectStorages}
      />,
    );

    expect(lastToolbarProps.endContent).toBeUndefined();

    render(
      <ProjectStorages
        project={{ ...project, statusReason: 'pending reason' }}
        storages={[]}
        projectStorages={projectStorages}
      />,
    );
    expect(screen.getByText('pending reason')).toBeInTheDocument();
  });

  it('covers blank-search and type-filter branches in filter callback', () => {
    render(
      <ProjectStorages
        project={project}
        storages={[]}
        projectStorages={projectStorages}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'blank-search' }));
    expect(lastTableProps.filters).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'type-filter' }));
    expect(lastTableProps.filters).toEqual([
      {
        field: 'storage',
        path: 'type',
        values: ['S3'],
      },
    ]);
  });
});
