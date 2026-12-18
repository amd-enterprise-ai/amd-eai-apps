// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import { DeleteProject } from '@/components/features/projects/DeleteProject';

const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockOnOpen = vi.fn();
const mockOnOpenChange = vi.fn();
const mockUseMutation = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('next/router', () => ({
  default: { push: vi.fn() },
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

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
    useMutation: (cfg: any) => mockUseMutation(cfg),
  };
});

vi.mock('@/services/app', () => ({
  deleteProject: vi.fn(),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({
    onPress,
    primary: _primary,
    icon: _icon,
    children,
    ...rest
  }: {
    onPress: () => void;
    primary?: boolean;
    icon?: React.ReactNode;
    children: React.ReactNode;
    [k: string]: unknown;
  }) => (
    <button {...rest} onClick={onPress}>
      {children}
    </button>
  ),
  ConfirmationModal: ({ onConfirm }: { onConfirm: () => void }) => (
    <button onClick={onConfirm}>confirm</button>
  ),
}));

describe('DeleteProject logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseMutation.mockImplementation((cfg) => ({
      isPending: false,
      mutate: () => cfg.onError?.(new Error('delete failed')),
    }));
  });

  it('opens the delete confirmation and reports mutation errors', () => {
    render(<DeleteProject project={{ id: 'p-1', name: 'Project 1' } as any} />);

    fireEvent.click(
      screen.getByRole('button', { name: 'settings.delete.action' }),
    );
    expect(mockOnOpen).toHaveBeenCalled();
    fireEvent.click(screen.getByText('confirm'));
    expect(mockToastError).toHaveBeenCalled();
    expect(mockOnOpenChange).toHaveBeenCalled();
  });
});
