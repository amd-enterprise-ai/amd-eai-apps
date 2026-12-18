// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';

import UserPage from '@/pages/users/[id]';

const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockTranslate = vi.fn(
  (k: string, _options?: Record<string, unknown>) => k,
);

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      mockTranslate(key, options),
  }),
}));

vi.mock('next/router', () => ({
  useRouter: () => ({ query: { id: 'u1' }, push: vi.fn() }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
    useQuery: (cfg: any) => mockUseQuery(cfg),
    useMutation: (cfg: any) => mockUseMutation(cfg),
  };
});

vi.mock('@/components/features/user', () => ({
  DeleteUser: () => <div>delete-user</div>,
  Projects: () => <div>projects-block</div>,
  UserRoles: () => <div>roles-block</div>,
}));

vi.mock('@amdenterpriseai/components', () => ({
  Card: ({ children }: any) => <div>{children}</div>,
  CardHeader: ({ children }: any) => <div>{children}</div>,
  CardBody: ({ children }: any) => <div>{children}</div>,
  FormFieldComponent: () => <div>field</div>,
  ManagedForm: ({ onFormSuccess }: any) => (
    <button
      onClick={() =>
        onFormSuccess({
          firstName: '  First  ',
          lastName: ' Last   ',
        })
      }
    >
      submit-form
    </button>
  ),
}));

const mockUser = {
  id: 'u1',
  firstName: 'John',
  lastName: 'Doe',
  email: 'john@example.com',
};

describe('users/[id] logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockTranslate.mockImplementation((k: string) => k);
    mockUseQuery.mockReturnValue({ data: mockUser });
    mockUseMutation.mockImplementation((cfg: any) => ({
      isPending: false,
      mutate: () => cfg.onSuccess?.(),
    }));
  });

  it('submits trimmed names and handles success side effects', () => {
    const mutateSpy = vi.fn();
    mockUseMutation.mockImplementationOnce((cfg: any) => ({
      isPending: false,
      mutate: (payload: unknown) => {
        mutateSpy(payload);
        cfg.onSuccess?.();
      },
    }));
    render(<UserPage user={mockUser as any} projects={[]} />);
    fireEvent.click(screen.getByText('submit-form'));
    expect(mutateSpy).toHaveBeenCalledWith({
      id: 'u1',
      firstName: 'First',
      lastName: 'Last',
    });
    expect(mockInvalidateQueries).toHaveBeenCalledWith({ queryKey: ['user'] });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'detail.edit.notification.success',
    );
  });

  it('handles mutation error side effects', () => {
    const consoleErrorSpy = vi
      .spyOn(console, 'error')
      .mockImplementation(() => undefined);
    mockUseMutation.mockImplementation((cfg: any) => ({
      isPending: false,
      mutate: () => cfg.onError?.(new Error('update failed')),
    }));

    render(<UserPage user={mockUser as any} projects={[]} />);
    fireEvent.click(screen.getByText('submit-form'));

    expect(mockToastError).toHaveBeenCalled();
    expect(consoleErrorSpy).toHaveBeenCalled();
    consoleErrorSpy.mockRestore();
  });
});
