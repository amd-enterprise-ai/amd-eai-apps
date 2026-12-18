// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';

import { DeleteUser } from '@/components/features/user/DeleteUser';

const mockOnOpen = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
  Trans: ({ children }: { children: any }) => <>{children}</>,
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { email: 'other@example.com' } },
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: vi.fn() }),
    useMutation: () => ({ mutate: vi.fn(), isPending: false }),
  };
});

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { success: vi.fn(), error: vi.fn() } }),
  useOverlayState: () => ({
    isOpen: false,
    onOpen: mockOnOpen,
    onOpenChange: vi.fn(),
  }),
}));

vi.mock('@/services/app', () => ({
  deleteUser: vi.fn(),
}));

describe('DeleteUser logic coverage', () => {
  it('opens the delete confirmation from the action button', () => {
    render(<DeleteUser id="1" email="user@example.com" />);
    const button = screen.getByRole('button', {
      name: 'detail.delete.action.label',
    });
    fireEvent.click(button);
    expect(mockOnOpen).toHaveBeenCalled();
  });
});
