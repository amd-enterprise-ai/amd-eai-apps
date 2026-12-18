// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { ProjectSecrets } from '@/components/features/projects/ProjectSecrets';

const mockUseAccessControl = vi.fn();
const mockUseQuery = vi.fn();
const mockRefetch = vi.fn();

let latestTableProps: any;
let latestAddButtonProps: any;
let latestTooltipState: any;

vi.mock('next-i18next', () => ({
  useTranslation: (ns?: string) => ({
    t: (k: string) => `${ns ? `${ns}:` : ''}${k}`,
  }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@/components/features/secrets/AddProjectSecretButton', () => ({
  default: (props: any) => {
    latestAddButtonProps = props;
    return (
      <button disabled={props.disabled} onClick={props.onOpenProjectSecret}>
        actions.addProjectSecret.label
      </button>
    );
  },
}));

vi.mock('@/components/features/secrets/DeleteSecretModal', () => ({
  default: ({ secret }: { secret: { name: string } | null }) => (
    <div>delete-modal:{secret?.name ?? 'none'}</div>
  ),
}));

vi.mock('@/components/features/secrets', () => ({
  AddSecret: ({ isOpen }: { isOpen: boolean }) => (
    <div>{isOpen ? 'add-secret-open' : 'add-secret-closed'}</div>
  ),
  AssignOrgSecretToProject: ({ isOpen }: { isOpen: boolean }) => (
    <div>{isOpen ? 'assign-open' : 'assign-closed'}</div>
  ),
}));

vi.mock('@/components/features/projects/ProjectSecretsTable', () => ({
  default: (props: any) => {
    latestTableProps = props;
    return (
      <div>
        <div>rows:{props.projectSecrets.length}</div>
        <button
          onClick={() =>
            props.actions?.[0]?.onPress({
              secret: { id: 's1', name: 'secret-a' },
              status: 'SYNCED',
            })
          }
        >
          trigger-delete
        </button>
      </div>
    );
  },
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({ isOpen: true, onOpenChange: vi.fn() }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionsToolbar: ({
    onFilterChange,
    onRefresh,
    endContent,
  }: {
    onFilterChange: (v: any) => void;
    onRefresh: () => void;
    endContent: React.ReactNode;
  }) => (
    <div>
      <button
        onClick={() =>
          onFilterChange({
            search: ['secret-a'],
            type: ['EXTERNAL_SECRETS'],
          })
        }
      >
        apply-filters
      </button>
      <button onClick={() => onFilterChange({ search: [''], type: [] })}>
        clear-filters
      </button>
      <button onClick={onRefresh}>refresh</button>
      <div>{endContent}</div>
    </div>
  ),
  Tooltip: ({
    isDisabled,
    content,
    children,
  }: {
    isDisabled: boolean;
    content: React.ReactNode;
    children: React.ReactNode;
  }) => {
    latestTooltipState = isDisabled;
    return (
      <div>
        <span>tooltip-{isDisabled ? 'disabled' : 'enabled'}</span>
        <div>{content}</div>
        {children}
      </div>
    );
  },
  Status: () => <div>project-status</div>,
  StatusError: ({ statusReason }: { statusReason: string }) => (
    <div>status-reason:{statusReason}</div>
  ),
}));

const baseProject = {
  id: 'p1',
  name: 'project-one',
  status: 'READY',
  statusReason: null,
};

const baseProjectSecrets = {
  data: [{ secret: { id: 's1', name: 'secret-a', type: 'EXTERNAL_SECRETS' } }],
};

describe('ProjectSecrets logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    latestTableProps = undefined;
    latestAddButtonProps = undefined;
    latestTooltipState = undefined;
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockUseQuery.mockReturnValue({
      data: baseProjectSecrets,
      isLoading: false,
      refetch: mockRefetch,
    });
  });

  it('applies and clears filters through toolbar callbacks', () => {
    render(
      <ProjectSecrets
        project={baseProject as any}
        secrets={[]}
        projectSecrets={baseProjectSecrets as any}
        projectStorages={{ data: [] } as any}
      />,
    );

    fireEvent.click(screen.getByText('apply-filters'));
    expect(latestTableProps.filters).toEqual([
      { field: 'secret', path: 'name', values: ['secret-a'] },
      { field: 'secret', path: 'type', values: ['EXTERNAL_SECRETS'] },
    ]);

    fireEvent.click(screen.getByText('clear-filters'));
    expect(latestTableProps.filters).toEqual([]);
  });

  it('wires refresh action and delete target into child components', () => {
    render(
      <ProjectSecrets
        project={baseProject as any}
        secrets={[]}
        projectSecrets={baseProjectSecrets as any}
        projectStorages={{ data: [] } as any}
      />,
    );

    fireEvent.click(screen.getByText('refresh'));
    expect(mockRefetch).toHaveBeenCalled();

    fireEvent.click(screen.getByText('trigger-delete'));
    expect(screen.getByText('delete-modal:secret-a')).toBeInTheDocument();
  });

  it('disables add button and tooltip when project is not ready', () => {
    render(
      <ProjectSecrets
        project={
          { ...baseProject, status: 'PENDING', statusReason: 'waiting' } as any
        }
        secrets={[]}
        projectSecrets={baseProjectSecrets as any}
        projectStorages={{ data: [] } as any}
      />,
    );
    expect(latestAddButtonProps.disabled).toBe(true);
    expect(latestTooltipState).toBe(false);
  });

  it('covers delete action disable predicate based on project storages', () => {
    render(
      <ProjectSecrets
        project={baseProject as any}
        secrets={[]}
        projectSecrets={baseProjectSecrets as any}
        projectStorages={
          {
            data: [{ storage: { secretId: 's1' } }],
          } as any
        }
      />,
    );
    expect(
      latestTableProps.actions[0].isDisabled({
        secret: { id: 's1' },
      }),
    ).toBe(true);
    expect(
      latestTableProps.actions[0].isDisabled({
        secret: { id: 'other' },
      }),
    ).toBe(false);
  });

  it('renders assignment section only for administrators', () => {
    const { rerender } = render(
      <ProjectSecrets
        project={baseProject as any}
        secrets={[]}
        projectSecrets={baseProjectSecrets as any}
        projectStorages={{ data: [] } as any}
      />,
    );
    expect(screen.getByText('assign-open')).toBeInTheDocument();

    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    rerender(
      <ProjectSecrets
        project={baseProject as any}
        secrets={[]}
        projectSecrets={baseProjectSecrets as any}
        projectStorages={{ data: [] } as any}
      />,
    );
    expect(screen.queryByText('assign-open')).not.toBeInTheDocument();
  });
});
