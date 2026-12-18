// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import AssignSecret from '@/components/features/secrets/AssignSecret';

const mockUpdateSecretAssignment = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mutationConfigs: any[] = [];

let lastDrawerProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/services/app', () => ({
  updateSecretAssignment: (...args: any[]) =>
    mockUpdateSecretAssignment(...args),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: vi.fn(),
    },
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({
      invalidateQueries: mockInvalidateQueries,
    }),
    useMutation: (cfg: any) => {
      mutationConfigs.push(cfg);
      return { mutate: vi.fn(), isPending: false };
    },
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  DrawerForm: (props: any) => {
    lastDrawerProps = props;
    return <div>drawer</div>;
  },
  FormFieldComponent: () => <div>field</div>,
  FormSelect: ({ children }: any) => <div>{children}</div>,
  SelectItem: ({ children }: any) => <div>{children}</div>,
}));

describe('AssignSecret logic coverage', () => {
  const secret = { id: 'sec-1', name: 'secret-1' } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    mutationConfigs.length = 0;
    lastDrawerProps = undefined;
  });

  it('covers mutation guard branch when secret is null', async () => {
    render(
      <AssignSecret
        isOpen
        secret={null}
        projects={[]}
        selectedProjectIds={[]}
        disabledProjectIds={[]}
        onClose={vi.fn()}
      />,
    );

    await expect(
      mutationConfigs[0].mutationFn({ projectIds: ['p1'] }),
    ).rejects.toThrow('Secret is null');
  });

  it('covers project-scoped invalidate query key in success callback', () => {
    const onClose = vi.fn();
    render(
      <AssignSecret
        isOpen
        secret={secret}
        project={{ id: 'project-1', name: 'Project 1' } as any}
        projects={[]}
        selectedProjectIds={[]}
        disabledProjectIds={[]}
        onClose={onClose}
      />,
    );

    mutationConfigs[0].onSuccess();
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['secrets', 'project-1'],
    });
    expect(mockToastSuccess).toHaveBeenCalledWith(
      'form.assign.notification.success',
    );
    expect(onClose).toHaveBeenCalled();
  });

  it('covers projectIds preprocess comma-split branch', () => {
    render(
      <AssignSecret
        isOpen
        secret={secret}
        projects={[]}
        selectedProjectIds={[]}
        disabledProjectIds={[]}
        onClose={vi.fn()}
      />,
    );

    const parsed = lastDrawerProps.validationSchema.safeParse({
      projectIds: 'p1,p2',
    });
    expect(parsed.success).toBe(true);
    if (!parsed.success) {
      throw new Error('expected parse success');
    }
    expect(parsed.data.projectIds).toEqual(['p1', 'p2']);
  });

  it('covers projectIds preprocess empty-string branch', () => {
    render(
      <AssignSecret
        isOpen
        secret={secret}
        projects={[]}
        selectedProjectIds={[]}
        disabledProjectIds={[]}
        onClose={vi.fn()}
      />,
    );

    const parsed = lastDrawerProps.validationSchema.safeParse({
      projectIds: '',
    });
    expect(parsed.success).toBe(true);
    if (!parsed.success) {
      throw new Error('expected parse success');
    }
    expect(parsed.data.projectIds).toEqual([]);
  });
});
