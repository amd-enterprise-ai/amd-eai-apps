// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type React from 'react';

import { useAccessControl } from '@/hooks/useAccessControl';
import { InvitedUsers } from '@/components/features/projects/InvitedUsers';
import { UserRole } from '@amdenterpriseai/types';
import wrapper from '@/__tests__/ProviderWrapper';

const mockDeleteUserFromProject = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockTranslate = vi.fn(
  (k: string, _options?: Record<string, unknown>) => k,
);
let capturedTableProps: any;
let mutationConfig: any;

const project = {
  id: 'project-1',
  name: 'Project 1',
  invitedUsers: [
    {
      id: 'user-1',
      email: 'invited1@example.com',
      role: UserRole.TEAM_MEMBER,
      invitedAt: '2025-01-01T00:00:00Z',
      invitedBy: 'admin@example.com',
    },
  ],
  users: [],
} as any;

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: vi.fn(),
}));

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      mockTranslate(key, options),
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: vi.fn(() => ({
      data: { idpLinked: false },
      isLoading: false,
    })),
    useMutation: vi.fn((config: any) => {
      mutationConfig = config;
      return {
        mutate: mockDeleteUserFromProject,
        isPending: false,
      };
    }),
    useQueryClient: vi.fn(() => ({
      invalidateQueries: mockInvalidateQueries,
    })),
  };
});

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@amdenterpriseai/hooks')>()),
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({
    children,
    onPress,
    ...props
  }: {
    children: React.ReactNode;
    onPress?: () => void;
    [key: string]: unknown;
  }) => (
    <button {...props} onClick={onPress}>
      {children}
    </button>
  ),
  Tooltip: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  ClientSideDataTable: (props: any) => {
    capturedTableProps = props;
    return (
      <div data-testid="invited-users-table">
        <button
          onClick={() => props.rowActions?.()[0]?.onPress?.(props.data[0])}
        >
          trigger-row-action
        </button>
      </div>
    );
  },
  ConfirmationModal: ({ onConfirm }: { onConfirm: () => void }) => (
    <button onClick={onConfirm}>confirm-remove</button>
  ),
}));

vi.mock('@/components/features/users/InviteUserModal', () => ({
  default: () => <div data-testid="invite-modal" />,
}));

describe('InvitedUsers logic', () => {
  beforeEach(() => {
    capturedTableProps = undefined;
    mutationConfig = undefined;
    mockDeleteUserFromProject.mockClear();
    mockInvalidateQueries.mockClear();
    mockToastSuccess.mockClear();
    mockToastError.mockClear();
    mockTranslate.mockImplementation((k: string) => k);
    vi.mocked(useAccessControl).mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: true,
      smtpEnabled: true,
      isTempPasswordRequired: false,
    });
  });

  it('passes row actions for administrators and removes selected invited user', async () => {
    render(<InvitedUsers project={project} />, { wrapper });
    expect(screen.getByTestId('invited-users-table')).toBeInTheDocument();

    fireEvent.click(screen.getByText('trigger-row-action'));
    fireEvent.click(screen.getByText('confirm-remove'));

    await waitFor(() => {
      expect(mockDeleteUserFromProject).toHaveBeenCalledWith({
        userId: 'user-1',
        projectId: 'project-1',
      });
    });
  });

  it('does not invoke delete mutation when project id is missing', () => {
    render(<InvitedUsers project={{ ...project, id: '' }} />, { wrapper });

    fireEvent.click(screen.getByText('trigger-row-action'));
    fireEvent.click(screen.getByText('confirm-remove'));

    expect(mockDeleteUserFromProject).not.toHaveBeenCalled();
  });

  it('hides table row actions for non-admin users', () => {
    vi.mocked(useAccessControl).mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: false,
      smtpEnabled: true,
      isTempPasswordRequired: false,
    });

    render(<InvitedUsers project={project} />, { wrapper });
    expect(capturedTableProps.rowActions).toBeUndefined();
  });

  it('runs mutation success and error callbacks', () => {
    render(<InvitedUsers project={project} />, { wrapper });

    mutationConfig.onSuccess();
    mutationConfig.onError();

    expect(mockToastSuccess).toHaveBeenCalled();
    expect(mockToastError).toHaveBeenCalled();
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['project'],
    });
  });
});
