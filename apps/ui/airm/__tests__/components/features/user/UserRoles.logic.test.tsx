// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { UserRoles } from '@/components/features/user/UserRoles';
import { UserRole } from '@amdenterpriseai/types';

const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockOnOpen = vi.fn();
const mockOnOpenChange = vi.fn();
const mockUseTranslation = vi.fn();
const mockUseMutation = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => mockUseTranslation(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: { success: mockToastSuccess, error: mockToastError },
  }),
  useOverlayState: () => ({
    isOpen: true,
    onOpen: mockOnOpen,
    onOpenChange: mockOnOpenChange,
  }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => ({ isRoleManagementEnabled: true }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
    useMutation: (cfg: any) => mockUseMutation(cfg),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({
    onPress,
    children,
    tertiary: _tertiary,
    ...rest
  }: {
    onPress: () => void;
    children: React.ReactNode;
    tertiary?: boolean;
    [key: string]: unknown;
  }) => (
    <button {...rest} onClick={onPress}>
      {children}
    </button>
  ),
  DrawerForm: ({ onFormSuccess }: { onFormSuccess: (value: any) => void }) => (
    <button onClick={() => onFormSuccess({ role: UserRole.TEAM_MEMBER })}>
      submit-role
    </button>
  ),
  FormFieldComponent: () => <div>field</div>,
  FormSelect: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  SelectItem: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
}));

vi.mock('@/components/features/user/ProjectAndRoleEntry', () => ({
  default: ({ name }: { name: string }) => <div>{name}</div>,
}));

describe('UserRoles logic coverage', () => {
  const user = {
    id: 'u-1',
    firstName: 'A',
    lastName: 'B',
    email: 'user@example.com',
    role: UserRole.PLATFORM_ADMIN,
    projects: [],
  } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    mockUseTranslation.mockReturnValue({ t: (key: string) => key });
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: () => cfg.onError?.(new Error('assign failed')),
    }));
  });

  it('opens the role form and reports mutation errors', () => {
    render(<UserRoles user={user} />);
    const editButton = screen.getByRole('button', {
      name: 'detail.projectsAndRoles.roles.actions.edit.title',
    });
    fireEvent.click(editButton);
    expect(mockOnOpen).toHaveBeenCalled();

    fireEvent.click(screen.getByText('submit-role'));
    expect(mockToastError).toHaveBeenCalled();
  });
});
