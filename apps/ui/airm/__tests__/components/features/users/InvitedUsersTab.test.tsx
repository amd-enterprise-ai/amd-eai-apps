// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { useAccessControl } from '@/hooks/useAccessControl';
import { mockInvitedUsersResponse } from '@/__mocks__/services/app/users.data';
import { InvitedUsersTab } from '@/components/features/users';
import wrapper from '@/__tests__/ProviderWrapper';
import '@testing-library/jest-dom';

const mockCancelInvitation = vi.fn();
const mockResendInvitation = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mutationConfigs: Array<any> = [];

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: vi.fn(() => ({
      data: mockInvitedUsersResponse,
      isFetching: false,
      isRefetching: false,
      refetch: vi.fn(),
      dataUpdatedAt: new Date(),
    })),
    useMutation: vi.fn((config: any) => {
      mutationConfigs.push(config);
      const mutate =
        mutationConfigs.length === 1
          ? mockCancelInvitation
          : mockResendInvitation;
      return { mutate, isPending: false };
    }),
    useQueryClient: vi.fn(() => ({
      invalidateQueries: mockInvalidateQueries,
    })),
  };
});

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => ({
  __esModule: true,
  ...(await importOriginal()),
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: vi.fn(() => ({
    isRoleManagementEnabled: true,
    isInviteEnabled: true,
    isAdministrator: true,
    smtpEnabled: true,
    isTempPasswordRequired: false,
  })),
}));

describe('InvitedUsersTab', () => {
  const mockOnInviteUserClick = vi.fn();

  beforeEach(() => {
    mutationConfigs.length = 0;
    vi.clearAllMocks();
    vi.mocked(useAccessControl).mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: true,
      smtpEnabled: true,
      isTempPasswordRequired: false,
    });
  });

  it('renders invited users list', () => {
    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    mockInvitedUsersResponse.data.forEach((user) => {
      expect(screen.getByText(user.email)).toBeInTheDocument();
    });
  });

  it('calls onInviteUserClick when invite button is clicked', async () => {
    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    await fireEvent.click(screen.getByText('actions.addUser'));
    expect(mockOnInviteUserClick).toHaveBeenCalled();
  });

  it('handles filter changes', async () => {
    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    const filterInput = screen.getByPlaceholderText('list.filter.placeholder');
    await fireEvent.change(filterInput, { target: { value: 'test' } });
    await waitFor(() => expect(filterInput).toHaveValue('test'));
  });

  it('opens cancel confirmation modal', async () => {
    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    await fireEvent.click(screen.getAllByLabelText('list.actions.label')[0]);
    await fireEvent.click(screen.getByText('list.actions.cancel.label'));
    expect(
      screen.getByText('list.actions.cancel.confirmation.title'),
    ).toBeInTheDocument();
  });

  it('opens resend confirmation and submits resend action', async () => {
    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    await fireEvent.click(screen.getAllByLabelText('list.actions.label')[0]);
    await fireEvent.click(screen.getByText('list.actions.resend.label'));
    expect(
      screen.getByText('list.actions.resend.confirmation.title'),
    ).toBeInTheDocument();
    await fireEvent.click(
      screen.getByText('list.actions.resend.confirmation.confirm'),
    );
    expect(mockResendInvitation).toHaveBeenCalledWith('1');
  });

  it('hides add button and resend action when disabled by access control', async () => {
    vi.mocked(useAccessControl).mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: false,
      isAdministrator: true,
      smtpEnabled: false,
      isTempPasswordRequired: false,
    });

    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    expect(screen.queryByText('actions.addUser')).not.toBeInTheDocument();
    await fireEvent.click(screen.getAllByLabelText('list.actions.label')[0]);
    expect(
      screen.queryByText('list.actions.resend.label'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('list.actions.cancel.label')).toBeInTheDocument();
  });

  it('runs mutation success and error callbacks', () => {
    render(
      <InvitedUsersTab
        initialData={mockInvitedUsersResponse}
        onInviteUserClick={mockOnInviteUserClick}
      />,
      { wrapper },
    );

    mutationConfigs[0].onSuccess();
    mutationConfigs[0].onError(new Error('cancel failed'));
    mutationConfigs[1].onSuccess();
    mutationConfigs[1].onError(new Error('resend failed'));

    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['invited-users'],
    });
    expect(mockToastSuccess).toHaveBeenCalled();
    expect(mockToastError).toHaveBeenCalled();
  });
});
