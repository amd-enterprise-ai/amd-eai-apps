// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render } from '@testing-library/react';
import type React from 'react';

import { AssignStorage } from '@/components/features/storages/AssignStorage';

let latestMutationConfig: any;
let latestDrawerProps: any;
const mockInvalidateQueries = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { success: vi.fn(), error: vi.fn() } }),
}));

vi.mock('@/services/app', () => ({
  updateStorageAssignment: vi.fn(),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
    useMutation: (cfg: any) => {
      latestMutationConfig = cfg;
      return { mutate: vi.fn(), isPending: false };
    },
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  DrawerForm: (props: any) => {
    latestDrawerProps = props;
    return <div>drawer</div>;
  },
  FormFieldComponent: () => <div>field</div>,
  FormSelect: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
  SelectItem: ({ children }: { children: React.ReactNode }) => (
    <div>{children}</div>
  ),
}));

describe('AssignStorage logic coverage', () => {
  const baseProps = {
    isOpen: true,
    storage: { id: 's1', name: 'storage-1' },
    projects: [{ id: 'p1', name: 'project-1' }],
    selectedProjectIds: [],
    disabledProjectIds: [],
    onClose: vi.fn(),
  };

  beforeEach(() => {
    latestMutationConfig = undefined;
    latestDrawerProps = undefined;
    mockInvalidateQueries.mockReset();
  });

  it('covers preprocess branch for comma-delimited projectIds', () => {
    render(<AssignStorage {...(baseProps as any)} />);
    const parsed = latestDrawerProps.validationSchema.safeParse({
      projectIds: 'p1,p2',
    });
    expect(parsed.success).toBe(true);
    if (!parsed.success) {
      throw new Error('Expected parse success');
    }
    expect(parsed.data.projectIds).toEqual(['p1', 'p2']);

    const parsedFallback = latestDrawerProps.validationSchema.safeParse({
      projectIds: '',
    });
    expect(parsedFallback.success).toBe(true);
    if (!parsedFallback.success) {
      throw new Error('Expected fallback parse success');
    }
    expect(parsedFallback.data.projectIds).toEqual([]);
  });

  it('covers mutation guard when storage is null', async () => {
    expect(() =>
      render(<AssignStorage {...(baseProps as any)} storage={null} />),
    ).toThrow();

    await expect(
      latestMutationConfig.mutationFn({
        projectIds: [],
      }),
    ).rejects.toThrow('Storage is null');
  });

  it('uses project-scoped query key when project is provided', () => {
    render(
      <AssignStorage
        {...(baseProps as any)}
        project={{ id: 'project-1', name: 'Project 1' }}
      />,
    );

    latestMutationConfig.onSuccess();
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['storage', 'project-1'],
    });
  });
});
