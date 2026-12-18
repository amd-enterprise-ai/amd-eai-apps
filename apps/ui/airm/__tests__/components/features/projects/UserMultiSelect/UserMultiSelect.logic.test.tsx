// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';

import { UserMultiSelect } from '@/components/features/projects/UserMultiSelect/UserMultiSelect';
import { UserRole } from '@amdenterpriseai/types';

const selectedDescriptions: string[] = [];

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    // Empty translations force subtitle fallback paths (subtitle || email).
    t: () => '',
  }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  SearchInput: ({ placeholder, onValueChange }: any) => (
    <input
      aria-label={placeholder}
      placeholder={placeholder}
      onChange={(e) => onValueChange((e.target as HTMLInputElement).value)}
    />
  ),
  Checkbox: ({ isSelected, onValueChange, 'aria-label': ariaLabel }: any) => (
    <button aria-label={ariaLabel} onClick={() => onValueChange(!isSelected)}>
      checkbox
    </button>
  ),
  Divider: () => <div>divider</div>,
  UserListEntry: ({ name, description, onPress, buttonLabel }: any) => {
    selectedDescriptions.push(description);
    return (
      <div>
        <span>{name}</span>
        <span>{description}</span>
        <button onClick={onPress}>{buttonLabel}</button>
      </div>
    );
  },
}));

describe('UserMultiSelect logic coverage', () => {
  const baseProps = {
    invitedUsers: [],
    onSelectionChange: vi.fn(),
    searchPlaceholder: 'Search users',
    selectedUsersLabel: 'Selected users',
    removeUserLabel: 'Remove',
    noUsersFoundLabel: 'No users found',
  };

  beforeEach(() => {
    selectedDescriptions.length = 0;
    vi.clearAllMocks();
  });

  it('covers display-name branches and subtitle fallbacks', () => {
    render(
      <UserMultiSelect
        {...baseProps}
        users={
          [
            {
              id: 'u2',
              email: 'first@example.com',
              firstName: 'OnlyFirst',
              role: UserRole.TEAM_MEMBER,
            },
            {
              id: 'u3',
              email: 'last@example.com',
              lastName: 'OnlyLast',
              role: UserRole.TEAM_MEMBER,
            },
            {
              id: 'u4',
              email: 'email-only@example.com',
              role: UserRole.TEAM_MEMBER,
            },
          ] as any
        }
      />,
    );

    expect(screen.getByText('OnlyFirst')).toBeInTheDocument();
    expect(screen.getByText('OnlyLast')).toBeInTheDocument();
    expect(
      screen.getAllByText('email-only@example.com').length,
    ).toBeGreaterThan(0);

    // Subtitle fallback: empty translation yields email subtitle in list.
    expect(screen.getAllByText('first@example.com').length).toBeGreaterThan(0);
  });

  it('covers checkbox onValueChange paths for select and deselect', () => {
    const onSelectionChange = vi.fn();
    render(
      <UserMultiSelect
        {...baseProps}
        onSelectionChange={onSelectionChange}
        users={
          [
            {
              id: 'u1',
              email: 'user1@example.com',
              firstName: 'User',
              lastName: 'One',
              role: UserRole.TEAM_MEMBER,
            },
          ] as any
        }
      />,
    );

    const checkbox = screen.getByRole('button', { name: 'One, User' });
    fireEvent.click(checkbox);
    expect(onSelectionChange).toHaveBeenLastCalledWith(['u1']);

    fireEvent.click(checkbox);
    expect(onSelectionChange).toHaveBeenLastCalledWith([]);

    // Selected section description fallback uses display name when subtitle is empty.
    expect(selectedDescriptions).toContain('One, User');
  });
});
