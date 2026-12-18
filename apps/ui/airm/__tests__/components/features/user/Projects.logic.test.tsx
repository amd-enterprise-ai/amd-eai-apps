// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';

import { Projects } from '@/components/features/user/Projects';

const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockUseMutation = vi.fn();
const mockAddUsersToProjectApi = vi.fn();
const mockDeleteUserFromProjectApi = vi.fn();

let lastActionButtonProps: any;
let lastDrawerProps: any;
let lastConfirmModalProps: any;
let addMutateSpy: any;
let deleteMutateSpy: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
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
  }),
}));

vi.mock('@/services/app', () => ({
  addUsersToProject: (...args: any[]) => mockAddUsersToProjectApi(...args),
  deleteUserFromProject: (...args: any[]) =>
    mockDeleteUserFromProjectApi(...args),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({
      invalidateQueries: vi.fn(),
    }),
    useMutation: (cfg: any) => mockUseMutation(cfg),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: (props: any) => {
    lastActionButtonProps = props;
    return <button onClick={props.onPress}>{props.children}</button>;
  },
  DrawerForm: (props: any) => {
    lastDrawerProps = props;
    return <div>drawer-form</div>;
  },
  ConfirmationModal: (props: any) => {
    lastConfirmModalProps = props;
    return <button onClick={props.onConfirm}>confirm-delete</button>;
  },
  FormFieldComponent: () => <div>form-field</div>,
  FormSelect: ({ children }: any) => <div>{children}</div>,
  SelectItem: ({ children }: any) => <div>{children}</div>,
}));

vi.mock('@/components/features/user/ProjectAndRoleEntry', () => ({
  default: ({ onPress }: any) => (
    <button onClick={onPress}>project-entry</button>
  ),
}));

describe('Projects logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    lastActionButtonProps = undefined;
    lastDrawerProps = undefined;
    lastConfirmModalProps = undefined;
    addMutateSpy = vi.fn();
    deleteMutateSpy = vi.fn();
    let mutationCall = 0;

    mockUseMutation.mockImplementation((cfg: any) => {
      const isAddMutation = mutationCall % 2 === 0;
      mutationCall += 1;

      if (isAddMutation) {
        addMutateSpy = vi.fn((payload: any) => {
          cfg.onError?.(new Error('add-failure'));
        });
        return { mutate: addMutateSpy, isPending: false };
      }

      deleteMutateSpy = vi.fn((payload: any) => {
        cfg.onError?.(new Error('delete-failure'));
      });
      return { mutate: deleteMutateSpy, isPending: false };
    });
  });

  it('covers translation and candidate-project fallback branches', () => {
    render(
      <Projects
        user={{
          id: 'u1',
          firstName: 'f',
          lastName: 'l',
          email: 'u1@example.com',
          role: 'PLATFORM_ADMIN' as any,
          projects: undefined as any,
        }}
        projects={[{ id: 'p1', name: 'Project 1', description: 'd' } as any]}
      />,
    );

    expect(lastActionButtonProps['aria-label']).toBe(
      'detail.projectsAndRoles.projects.actions.add.title',
    );

    const result = lastDrawerProps.validationSchema.safeParse({
      project: '   ',
    });
    expect(result.success).toBe(false);
  });

  it('covers add/delete error handlers and delete guard branch', () => {
    render(
      <Projects
        user={{
          id: 'u2',
          firstName: 'f',
          lastName: 'l',
          email: 'u2@example.com',
          role: 'PLATFORM_ADMIN' as any,
          projects: [{ id: 'p1', name: 'Project 1', description: 'd' }] as any,
        }}
        projects={[
          { id: 'p1', name: 'Project 1', description: 'd' } as any,
          { id: 'p2', name: 'Project 2', description: 'd' } as any,
        ]}
      />,
    );

    // Guard path: selectedProject is still null, so no delete mutation call.
    fireEvent.click(screen.getByRole('button', { name: 'confirm-delete' }));
    expect(deleteMutateSpy).not.toHaveBeenCalled();

    // Add mutation error path (toast.error + console.error)
    lastDrawerProps.onFormSuccess({ project: 'p2' });
    expect(addMutateSpy).toHaveBeenCalledWith({
      userIds: ['u2'],
      projectId: 'p2',
    });

    // Delete mutation error path after selecting project
    fireEvent.click(screen.getByRole('button', { name: 'project-entry' }));
    lastConfirmModalProps.onConfirm();
    expect(deleteMutateSpy).toHaveBeenCalledWith({
      userId: 'u2',
      projectId: 'p1',
    });

    expect(mockToastError).toHaveBeenCalledTimes(2);
    expect(mockToastSuccess).not.toHaveBeenCalled();
  });
});
