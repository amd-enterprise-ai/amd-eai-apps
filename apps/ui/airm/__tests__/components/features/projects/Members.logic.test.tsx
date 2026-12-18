// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import { Members } from '@/components/features/projects/Members';

const mockUseAccessControl = vi.fn();
const mockDeleteMutate = vi.fn();
const mockAddMutate = vi.fn();
const mockRefetch = vi.fn();

let lastToolbarProps: any;
let lastTableProps: any;
let lastConfirmProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
  Trans: ({ children }: any) => children,
}));

vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { email: 'admin@example.com' } },
    update: vi.fn(),
  }),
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

vi.mock('@/services/app', () => ({
  fetchUsers: vi.fn(),
  fetchInvitedUsers: vi.fn(),
  deleteUserFromProject: vi.fn(),
  addUsersToProject: vi.fn(),
}));

vi.mock('@/utils/projects', () => ({
  getCandidateUsersForProject: () => [],
  getCandidateInvitedUsersForProject: () => [],
}));

vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    getFilteredData: (data: any) => data,
    displayTimestamp: () => 'formatted-time',
  };
});

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: vi.fn() }),
    useQuery: (cfg: any) => {
      if (cfg.queryKey[0] === 'users') {
        return {
          data: { data: [{ id: 'u1', email: 'member@example.com' }] },
          isFetching: false,
          isRefetching: false,
          refetch: mockRefetch,
          dataUpdatedAt: 0,
        };
      }
      return { data: { data: [] } };
    },
    useMutation: (cfg: any) => {
      if (String(cfg.mutationFn).includes('deleteUserFromProject')) {
        return { mutate: mockDeleteMutate, isPending: false };
      }
      return { mutate: mockAddMutate, isPending: false };
    },
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ActionsToolbar: (props: any) => {
    lastToolbarProps = props;
    return <div>toolbar</div>;
  },
  ActionButton: () => <button>add-member</button>,
  ClientSideDataTable: (props: any) => {
    lastTableProps = props;
    return <div>table</div>;
  },
  DrawerForm: () => <div>drawer</div>,
  ConfirmationModal: (props: any) => {
    lastConfirmProps = props;
    return <div>confirm</div>;
  },
}));

vi.mock('@/components/features/projects/UserMultiSelect', () => ({
  UserMultiSelect: () => <div>multi-select</div>,
}));

describe('Members logic coverage', () => {
  const project = {
    id: 'p1',
    name: 'Project 1',
    users: [
      {
        id: 'u1',
        firstName: 'User',
        lastName: 'One',
        email: 'member@example.com',
      },
    ],
    invitedUsers: [],
  } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    lastToolbarProps = undefined;
    lastTableProps = undefined;
    lastConfirmProps = undefined;
  });

  it('covers non-admin toolbar/table branches and lastActive fallback renderer', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(<Members project={project} />);

    expect(lastToolbarProps.endContent).toBeUndefined();
    expect(lastTableProps.rowActions).toBeUndefined();
    expect(
      lastTableProps.customRenderers.lastActive({
        id: 'u2',
        firstName: 'No',
        lastName: 'Activity',
        email: 'none@example.com',
      }),
    ).toBe('-');
    expect(
      lastTableProps.customRenderers.lastActive({
        id: 'u3',
        firstName: 'Has',
        lastName: 'Activity',
        email: 'has@example.com',
        lastActiveAt: '2026-01-01T00:00:00.000Z',
      }),
    ).toBe('formatted-time');
  });

  it('covers remove guard when no selected user exists', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    render(<Members project={project} />);

    // Trigger the confirmation callback without selecting a row first.
    lastConfirmProps.onConfirm();
    expect(mockDeleteMutate).not.toHaveBeenCalled();
  });
});
