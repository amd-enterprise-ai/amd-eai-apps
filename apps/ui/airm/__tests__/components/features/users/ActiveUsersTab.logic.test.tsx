// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { useAccessControl } from '@/hooks/useAccessControl';
import { mockUsersResponse } from '@/__mocks__/services/app/users.data';
import { ActiveUsersTab } from '@/components/features/users/ActiveUsersTab';
import { UserTableField } from '@/types/enums/user-table-fields';
import wrapper from '@/__tests__/ProviderWrapper';

const mockPush = vi.fn();
const mockGetFilteredData = vi.fn((data, _filters) => data);
const mockUseQuery = vi.fn();
let capturedTableProps: any;

vi.mock('next/router', () => ({
  useRouter: () => ({
    push: mockPush,
  }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: vi.fn(),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    getFilteredData: (data: any, filters: any) =>
      mockGetFilteredData(data, filters),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ActionsToolbar: ({
    onFilterChange,
    endContent,
  }: {
    onFilterChange: (v: Record<string, unknown>) => void;
    endContent?: React.ReactNode;
  }) => (
    <div>
      {endContent}
      <input
        data-testid="filter-input"
        onChange={(e) =>
          onFilterChange({ search: [(e.target as HTMLInputElement).value] })
        }
      />
    </div>
  ),
  ClientSideDataTable: (props: any) => {
    capturedTableProps = props;
    return (
      <div>
        <button onClick={() => props.onRowPressed?.(props.data[0].id)}>
          row
        </button>
        <button onClick={() => props.rowActions?.[0]?.onPress?.(props.data[1])}>
          row-action
        </button>
      </div>
    );
  },
  DateDisplay: ({ date }: { date: string }) => <span>{date}</span>,
}));

vi.mock('@/components/features/users/InviteUserButton', () => ({
  InviteUserButton: ({
    onClick,
    label,
  }: {
    onClick: () => void;
    label: string;
  }) => (
    <button aria-label={label} onClick={onClick}>
      {label}
    </button>
  ),
}));

describe('ActiveUsersTab logic', () => {
  const onInviteUserClick = vi.fn();

  beforeEach(() => {
    capturedTableProps = undefined;
    mockPush.mockClear();
    mockGetFilteredData.mockClear();
    onInviteUserClick.mockClear();
    mockUseQuery.mockImplementation(() => ({
      data: mockUsersResponse,
      isFetching: false,
      isRefetching: false,
      refetch: vi.fn(),
      dataUpdatedAt: new Date(),
    }));
    vi.mocked(useAccessControl).mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: true,
      smtpEnabled: true,
      isTempPasswordRequired: false,
    });
  });

  it('wires row and row-action navigation handlers', () => {
    render(
      <ActiveUsersTab
        initialData={mockUsersResponse}
        onInviteUserClick={onInviteUserClick}
      />,
      { wrapper },
    );

    fireEvent.click(screen.getByText('row'));
    fireEvent.click(screen.getByText('row-action'));
    expect(mockPush).toHaveBeenCalledWith('/users/1');
    expect(mockPush).toHaveBeenCalledWith('/users/2');
  });

  it('renders invite button when enabled and triggers callback', () => {
    render(
      <ActiveUsersTab
        initialData={mockUsersResponse}
        onInviteUserClick={onInviteUserClick}
      />,
      { wrapper },
    );

    fireEvent.click(screen.getByLabelText('actions.addUser.label'));
    expect(onInviteUserClick).toHaveBeenCalledTimes(1);
  });

  it('hides invite button when invite is disabled', () => {
    vi.mocked(useAccessControl).mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: false,
      isAdministrator: true,
      smtpEnabled: true,
      isTempPasswordRequired: false,
    });

    render(
      <ActiveUsersTab
        initialData={mockUsersResponse}
        onInviteUserClick={onInviteUserClick}
      />,
      { wrapper },
    );

    expect(
      screen.queryByLabelText('actions.addUser.label'),
    ).not.toBeInTheDocument();
  });

  it('updates filter state for search text and clear search', () => {
    render(
      <ActiveUsersTab
        initialData={mockUsersResponse}
        onInviteUserClick={onInviteUserClick}
      />,
      { wrapper },
    );

    fireEvent.change(screen.getByTestId('filter-input'), {
      target: { value: 'first' },
    });
    fireEvent.change(screen.getByTestId('filter-input'), {
      target: { value: '' },
    });

    expect(mockGetFilteredData).toHaveBeenCalled();
    expect((mockGetFilteredData.mock.calls as any[][]).at(-1)?.[1]).toEqual([]);
  });

  it('covers custom renderers and comparators', () => {
    render(
      <ActiveUsersTab
        initialData={mockUsersResponse}
        onInviteUserClick={onInviteUserClick}
      />,
      { wrapper },
    );

    const sample = mockUsersResponse.data[0];
    expect(
      capturedTableProps.customRenderers[UserTableField.NAME](sample),
    ).toBe(`${sample.firstName} ${sample.lastName}`);
    expect(
      capturedTableProps.customRenderers[UserTableField.ROLES](sample),
    ).toBe(sample.role);
    expect(
      capturedTableProps.customRenderers[UserTableField.CREATED_AT](sample)
        .props.date,
    ).toBe(sample.createdAt);
    expect(
      capturedTableProps.customRenderers[UserTableField.CREATED_AT]({
        ...sample,
        createdAt: undefined,
      }),
    ).toBe('-');
    expect(
      capturedTableProps.customComparator[UserTableField.ROLES](sample, {
        ...sample,
        role: 'zzzz',
      }),
    ).toBeLessThan(0);
    expect(
      capturedTableProps.customComparator[UserTableField.CREATED_AT](
        { ...sample, createdAt: '2026-01-01T00:00:00Z' },
        { ...sample, createdAt: '2026-01-02T00:00:00Z' },
      ),
    ).toBeLessThan(0);
  });

  it('falls back to undefined filtered data when query data is missing', () => {
    mockUseQuery.mockReturnValue({
      data: undefined,
      isFetching: false,
      isRefetching: false,
      refetch: vi.fn(),
      dataUpdatedAt: new Date(),
    });
    render(
      <ActiveUsersTab
        initialData={mockUsersResponse}
        onInviteUserClick={onInviteUserClick}
      />,
      { wrapper },
    );
    expect(capturedTableProps).toBeUndefined();
  });
});
