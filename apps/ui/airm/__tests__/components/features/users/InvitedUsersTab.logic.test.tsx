// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { act, fireEvent, render, screen } from '@testing-library/react';

import { InvitedUsersTab } from '@/components/features/users/InvitedUsersTab';

const mockUseAccessControl = vi.fn();
const mockGetFilteredData = vi.fn();
const mockCancelInvitation = vi.fn();
const mockResendInvitation = vi.fn();

let currentInvitedData: any;
let lastTableProps: any;
let modalProps: any[] = [];

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({
    isOpen: true,
    onOpen: vi.fn(),
    onOpenChange: vi.fn(),
  }),
  useSystemToast: () => ({
    toast: { success: vi.fn(), error: vi.fn() },
  }),
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    getFilteredData: (...args: any[]) => mockGetFilteredData(...args),
  };
});

vi.mock('@/services/app', () => ({
  fetchInvitedUsers: vi.fn(),
  deleteUser: vi.fn(),
  resendInvitation: vi.fn(),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: vi.fn() }),
    useQuery: () => ({
      data: currentInvitedData,
      isFetching: false,
      isRefetching: false,
      refetch: vi.fn(),
      dataUpdatedAt: 0,
    }),
    useMutation: (() => {
      let idx = 0;
      return () => {
        idx += 1;
        return {
          mutate: idx % 2 === 1 ? mockCancelInvitation : mockResendInvitation,
          isPending: false,
        };
      };
    })(),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ActionsToolbar: (props: any) => (
    <div>
      <button onClick={() => props.onFilterChange({ search: ['abc'] })}>
        filter-on
      </button>
      <button onClick={() => props.onFilterChange({ search: [''] })}>
        filter-off
      </button>
      {props.endContent}
    </div>
  ),
  ClientSideDataTable: (props: any) => {
    lastTableProps = props;
    return <div>table</div>;
  },
  ConfirmationModal: (props: any) => {
    modalProps.push(props);
    return <div>modal</div>;
  },
  DateDisplay: ({ date }: any) => <span>{date}</span>,
}));

vi.mock('@/components/features/users/InviteUserButton', () => ({
  InviteUserButton: ({ onClick, label }: any) => (
    <button onClick={onClick}>{label}</button>
  ),
}));

describe('InvitedUsersTab logic coverage', () => {
  const initialData = {
    data: [{ id: 'inv1', email: 'inv1@example.com', invitedAt: '2026-01-01' }],
  } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    currentInvitedData = initialData;
    lastTableProps = undefined;
    modalProps = [];
    mockUseAccessControl.mockReturnValue({
      isInviteEnabled: true,
      smtpEnabled: true,
    });
    mockGetFilteredData.mockImplementation((data: any, filters: any[]) => {
      if (!filters?.length) return data;
      return data.filter((u: any) =>
        String(u.email).includes(String(filters[0].values[0])),
      );
    });
  });

  it('covers filter branches and no-data table branch', () => {
    currentInvitedData = undefined;
    const { rerender } = render(
      <InvitedUsersTab initialData={initialData} onInviteUserClick={vi.fn()} />,
    );
    expect(screen.queryByText('table')).not.toBeInTheDocument();

    currentInvitedData = initialData;
    rerender(
      <InvitedUsersTab initialData={initialData} onInviteUserClick={vi.fn()} />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'filter-on' }));
    expect(mockGetFilteredData).toHaveBeenCalledWith(
      initialData.data,
      expect.arrayContaining([expect.objectContaining({ values: ['abc'] })]),
    );

    fireEvent.click(screen.getByRole('button', { name: 'filter-off' }));
    expect(mockGetFilteredData).toHaveBeenCalledWith(initialData.data, []);
  });

  it('covers cancel and resend confirm guards/calls', () => {
    render(
      <InvitedUsersTab initialData={initialData} onInviteUserClick={vi.fn()} />,
    );

    modalProps[0].onConfirm();
    modalProps[1].onConfirm();
    expect(mockCancelInvitation).not.toHaveBeenCalled();
    expect(mockResendInvitation).not.toHaveBeenCalled();

    const cancelAction = lastTableProps.rowActions.find(
      (a: any) => a.key === 'cancel',
    );
    const resendAction = lastTableProps.rowActions.find(
      (a: any) => a.key === 'resend',
    );
    act(() => {
      cancelAction.onPress({ id: 'inv1', email: 'inv1@example.com' });
    });
    act(() => {
      resendAction.onPress({ id: 'inv1', email: 'inv1@example.com' });
    });

    const latestCancelModal = modalProps[modalProps.length - 2];
    const latestResendModal = modalProps[modalProps.length - 1];
    latestCancelModal.onConfirm();
    latestResendModal.onConfirm();
    expect(mockCancelInvitation).toHaveBeenCalledWith('inv1');
    expect(mockResendInvitation).toHaveBeenCalledWith('inv1');
  });
});
