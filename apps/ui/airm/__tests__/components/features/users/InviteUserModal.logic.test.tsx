// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import InviteUserModal from '@/components/features/users/InviteUserModal';

const mockT = vi.fn((key: string) => key);
const mockUseQuery = vi.fn();

let renderValueEmptyResult: any;
let renderValueMissingProjectResult: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: mockT }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-query')>();
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
    useMutation: () => ({
      mutate: vi.fn(),
      isPending: false,
    }),
    useQueryClient: () => ({
      invalidateQueries: vi.fn(),
    }),
  };
});

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => ({
    isTempPasswordRequired: false,
  }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: {
      success: vi.fn(),
      error: vi.fn(),
    },
  }),
}));

vi.mock('@/services/app', () => ({
  fetchUsers: vi.fn(),
  fetchInvitedUsers: vi.fn(),
  fetchProjects: vi.fn(),
  inviteUser: vi.fn(),
}));

vi.mock('@amdenterpriseai/components', () => ({
  SelectItem: ({ children }: any) => <div>{children}</div>,
  DrawerForm: (props: any) => {
    const form = {
      formState: { errors: {} },
      register: vi.fn(),
    };
    return <div>{props.renderFields(form)}</div>;
  },
  Alert: ({ description }: any) => <div>{description}</div>,
  FormFieldComponent: () => <div>email-field</div>,
  FormPasswordInput: () => <div>temp-password</div>,
  FormSelect: (props: any) => {
    if (
      props.name === 'projectIds' &&
      typeof props.renderValue === 'function'
    ) {
      renderValueEmptyResult = props.renderValue([]);
      renderValueMissingProjectResult = props.renderValue([
        { key: 'missing-project' },
      ]);
    }
    return <div>{props.children}</div>;
  },
}));

describe('InviteUserModal logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    renderValueEmptyResult = undefined;
    renderValueMissingProjectResult = undefined;
    mockT.mockImplementation((key: string) => key);
    mockUseQuery.mockImplementation((cfg: any) => {
      const key = Array.isArray(cfg.queryKey) ? cfg.queryKey[0] : cfg.queryKey;
      if (key === 'users' || key === 'invited-users' || key === 'projects') {
        return { data: { data: [] } };
      }
      return { data: cfg.initialData };
    });
  });

  it('covers renderValue and schema fallback branches', () => {
    render(<InviteUserModal isOpen={true} onOpenChange={vi.fn()} />);

    expect(renderValueEmptyResult).toBeNull();
    expect(renderValueMissingProjectResult).toBe('missing-project');
  });
});
