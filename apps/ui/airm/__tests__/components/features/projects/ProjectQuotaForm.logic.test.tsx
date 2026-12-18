// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';

import { ProjectQuotaForm } from '@/components/features/projects/ProjectQuotaForm';
import { QuotaAllocationEditFields } from '@/types/enums/quotas-form-fields';

const mockMutate = vi.fn();
let latestManagedFormProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => ({ isAdministrator: true }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { success: vi.fn(), error: vi.fn() } }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({
      cancelQueries: vi.fn(),
      getQueryData: vi.fn(),
      setQueryData: vi.fn(),
      invalidateQueries: vi.fn(),
    }),
    useMutation: () => ({
      mutate: mockMutate,
      isPending: false,
    }),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  Alert: ({ description }: any) => <div>{description}</div>,
  ManagedForm: (props: any) => {
    latestManagedFormProps = props;
    return (
      <button
        onClick={() =>
          props.onFormSuccess({
            [QuotaAllocationEditFields.CPU]: 4,
            [QuotaAllocationEditFields.RAM]: 8,
            [QuotaAllocationEditFields.DISK]: 16,
          })
        }
      >
        submit
      </button>
    );
  },
}));

vi.mock('@/components/features/quotas', () => ({
  AllocationSettings: () => <div>allocation-settings</div>,
}));

describe('ProjectQuotaForm logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    latestManagedFormProps = undefined;
  });

  it('falls back gpuCount to zero when GPU value is omitted in submit payload', () => {
    render(
      <ProjectQuotaForm
        project={
          {
            id: 'p1',
            description: 'Project',
            gpuPreemption: { enabled: false, idleTimeSeconds: 1800 },
            quota: {
              cpuMilliCores: 1000,
              memoryBytes: 1024 * 1024 * 1024,
              ephemeralStorageBytes: 2 * 1024 * 1024 * 1024,
              gpuCount: 1,
            },
          } as any
        }
        cluster={{} as any}
      />,
    );

    fireEvent.click(screen.getByText('submit'));
    expect(mockMutate).toHaveBeenCalledWith(
      expect.objectContaining({
        quota: expect.objectContaining({
          gpuCount: 0,
        }),
      }),
    );
    expect(latestManagedFormProps).toBeTruthy();
  });
});
