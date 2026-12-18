// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render, screen } from '@testing-library/react';
import { useEffect } from 'react';

import ProjectBasicInfoForm from '@/components/features/projects/ProjectBasicInfoForm';

const mockUseAccessControl = vi.fn();
let lastManagedFormProps: any;
let managedFormMountCount = 0;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: { success: vi.fn(), error: vi.fn() },
  }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@/services/app', () => ({
  getCluster: vi.fn(async () => ({ id: 'c1', name: 'Cluster 1' })),
  updateProject: vi.fn(),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: vi.fn() }),
    useQuery: (cfg: any) => ({ data: cfg.initialData }),
    useMutation: () => ({ mutate: vi.fn(), isPending: false }),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  ManagedForm: (props: any) => {
    lastManagedFormProps = props;
    useEffect(() => {
      managedFormMountCount += 1;
    }, []);
    return <div>managed-form</div>;
  },
  FormFieldComponent: () => <div>field</div>,
  FormSelect: ({ children }: any) => <div>{children}</div>,
  SelectItem: ({ children }: any) => <div>{children}</div>,
}));

vi.mock('@/components/features/projects/ProjectGpuPreemptionReadOnly', () => ({
  ProjectGpuPreemptionReadOnly: () => <div>gpu-preemption-read-only</div>,
}));

vi.mock('@/components/features/projects/ProjectWorkloadPreemption', () => ({
  ProjectWorkloadPreemption: () => <div>gpu-preemption-editable</div>,
}));

describe('ProjectBasicInfoForm logic coverage', () => {
  const baseProject = {
    id: 'p1',
    name: 'Project 1',
    description: 'desc',
    clusterId: 'c1',
    quota: {
      cpuMilliCores: 1000,
      gpuCount: 1,
      memoryBytes: 1024,
      ephemeralStorageBytes: 2048,
    },
    users: [],
    invitedUsers: [],
    gpuPreemption: {
      enabled: true,
      policy: 'Always',
      threshold: 20,
      gracePeriod: 5,
    },
  } as any;

  const baseCluster = { id: 'c1', name: 'Cluster 1' } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    lastManagedFormProps = undefined;
    managedFormMountCount = 0;
  });

  it('shows read-only project details to non-administrators', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });

    render(
      <ProjectBasicInfoForm project={baseProject} cluster={baseCluster} />,
    );

    expect(screen.queryByText('managed-form')).not.toBeInTheDocument();
    expect(screen.getByText(baseProject.name)).toBeInTheDocument();
    expect(screen.getByText(baseProject.description)).toBeInTheDocument();
    expect(screen.getByText('gpu-preemption-read-only')).toBeInTheDocument();
  });

  it('resets the form when the saved GPU preemption settings change', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });

    const { rerender } = render(
      <ProjectBasicInfoForm project={baseProject} cluster={baseCluster} />,
    );
    expect(managedFormMountCount).toBe(1);

    rerender(
      <ProjectBasicInfoForm
        project={{
          ...baseProject,
          gpuPreemption: { ...baseProject.gpuPreemption },
        }}
        cluster={baseCluster}
      />,
    );
    expect(managedFormMountCount).toBe(1);

    rerender(
      <ProjectBasicInfoForm
        project={{
          ...baseProject,
          gpuPreemption: { ...baseProject.gpuPreemption, threshold: 30 },
        }}
        cluster={baseCluster}
      />,
    );
    expect(managedFormMountCount).toBe(2);
  });

  it('keeps the form when only settings of disabled GPU preemption change', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    const disabledProject = {
      ...baseProject,
      gpuPreemption: { ...baseProject.gpuPreemption, enabled: false },
    };

    const { rerender } = render(
      <ProjectBasicInfoForm project={disabledProject} cluster={baseCluster} />,
    );
    rerender(
      <ProjectBasicInfoForm
        project={{
          ...disabledProject,
          gpuPreemption: { ...disabledProject.gpuPreemption, threshold: 30 },
        }}
        cluster={baseCluster}
      />,
    );
    expect(managedFormMountCount).toBe(1);
  });

  it('rejects descriptions shorter than the minimum length', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });

    render(
      <ProjectBasicInfoForm project={baseProject} cluster={baseCluster} />,
    );

    expect(lastManagedFormProps).toBeTruthy();
    const parsed = lastManagedFormProps.validationSchema.safeParse({
      name: baseProject.name,
      description: 'x',
      clusterId: baseProject.clusterId,
      gpuPreemptionEnabled: false,
      gpuPreemptionPolicy: undefined,
      gpuPreemptionThreshold: undefined,
      gpuPreemptionGracePeriod: undefined,
    });
    expect(parsed.success).toBe(false);
  });
});
