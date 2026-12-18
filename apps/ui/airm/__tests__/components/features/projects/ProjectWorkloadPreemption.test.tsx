// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render, screen } from '@testing-library/react';
import { fireEvent } from '@testing-library/react';
import { useForm } from 'react-hook-form';
import type { TFunction } from 'i18next';

import { ProjectWorkloadPreemption } from '@/components/features/projects/ProjectWorkloadPreemption';
import { GpuPreemptionPolicy } from '@/types/enums/gpu-preemption-policy';
import { ProjectGpuPreemptionFormFields } from '@/types/enums/project-form-fields';

const formSelectSpy = vi.fn();
const formNumberInputSpy = vi.fn();
const mockT = ((key: string) => key) as unknown as TFunction;

vi.mock('@amdenterpriseai/components', () => ({
  Tooltip: ({ children, content }: any) => (
    <div>
      <span>{content}</span>
      {children}
    </div>
  ),
  FormSwitch: ({ children }: any) => <div>{children}</div>,
  FormSelect: (props: any) => {
    formSelectSpy(props);
    return <div>form-select</div>;
  },
  FormNumberInput: (props: any) => {
    formNumberInputSpy(props);
    return <div>form-number-input</div>;
  },
  SelectItem: ({ children }: any) => <div>{children}</div>,
}));

function createFormMock(initialValues: Record<string, unknown>) {
  const values = { ...initialValues };
  return {
    watch: vi.fn((name: string) => values[name]),
    getValues: vi.fn((name: string) => values[name]),
    setValue: vi.fn((name: string, value: unknown) => {
      values[name] = value;
    }),
  } as any;
}

describe('ProjectWorkloadPreemption', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders only toggle when preemption is disabled', () => {
    const form = createFormMock({
      [ProjectGpuPreemptionFormFields.ENABLED]: false,
    });

    render(<ProjectWorkloadPreemption form={form} t={mockT} />);

    expect(
      screen.getByText('modal.create.form.preemption.sectionTitle'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('modal.create.form.preemption.tooltip'),
    ).toBeInTheDocument();
    expect(formSelectSpy).not.toHaveBeenCalled();
    expect(formNumberInputSpy).not.toHaveBeenCalled();
    expect(form.setValue).not.toHaveBeenCalled();
  });

  it('seeds defaults when toggled on with invalid values', () => {
    let testForm: any;
    const Harness = () => {
      const form = useForm({
        defaultValues: {
          [ProjectGpuPreemptionFormFields.ENABLED]: false,
          [ProjectGpuPreemptionFormFields.POLICY]: 'unsupported' as any,
          [ProjectGpuPreemptionFormFields.THRESHOLD]: Number.NaN as any,
          [ProjectGpuPreemptionFormFields.GRACE_PERIOD]: undefined as any,
        },
      });
      testForm = form;
      return (
        <div>
          <ProjectWorkloadPreemption form={form as any} t={mockT} />
          <button
            onClick={() =>
              form.setValue(ProjectGpuPreemptionFormFields.ENABLED, true)
            }
          >
            enable-preemption
          </button>
        </div>
      );
    };

    render(<Harness />);
    const setValueSpy = vi.spyOn(testForm, 'setValue');
    fireEvent.click(screen.getByRole('button', { name: 'enable-preemption' }));

    expect(setValueSpy).toHaveBeenCalledWith(
      ProjectGpuPreemptionFormFields.POLICY,
      GpuPreemptionPolicy.OnPressure,
      { shouldValidate: true, shouldDirty: false },
    );
    expect(setValueSpy).toHaveBeenCalledWith(
      ProjectGpuPreemptionFormFields.THRESHOLD,
      10,
      { shouldValidate: true, shouldDirty: false },
    );
    expect(setValueSpy).toHaveBeenCalledWith(
      ProjectGpuPreemptionFormFields.GRACE_PERIOD,
      30,
      { shouldValidate: true, shouldDirty: false },
    );
    expect(formSelectSpy).toHaveBeenCalled();
    expect(formNumberInputSpy).toHaveBeenCalledTimes(2);
  });

  it('does not reseed defaults when already enabled with valid values', () => {
    const form = createFormMock({
      [ProjectGpuPreemptionFormFields.ENABLED]: true,
      [ProjectGpuPreemptionFormFields.POLICY]: GpuPreemptionPolicy.Always,
      [ProjectGpuPreemptionFormFields.THRESHOLD]: 50,
      [ProjectGpuPreemptionFormFields.GRACE_PERIOD]: 15,
    });

    render(<ProjectWorkloadPreemption form={form} t={mockT} />);

    expect(form.setValue).not.toHaveBeenCalled();
    expect(formSelectSpy).toHaveBeenCalled();
    expect(formNumberInputSpy).toHaveBeenCalledTimes(2);
  });

  it('does not set defaults when toggled on with already-valid values', () => {
    let testForm: any;
    const Harness = () => {
      const form = useForm({
        defaultValues: {
          [ProjectGpuPreemptionFormFields.ENABLED]: false,
          [ProjectGpuPreemptionFormFields.POLICY]: GpuPreemptionPolicy.Always,
          [ProjectGpuPreemptionFormFields.THRESHOLD]: 25,
          [ProjectGpuPreemptionFormFields.GRACE_PERIOD]: 5,
        },
      });
      testForm = form;
      return (
        <div>
          <ProjectWorkloadPreemption form={form as any} t={mockT} />
          <button
            onClick={() =>
              form.setValue(ProjectGpuPreemptionFormFields.ENABLED, true)
            }
          >
            enable-valid-preemption
          </button>
        </div>
      );
    };

    render(<Harness />);
    const setValueSpy = vi.spyOn(testForm, 'setValue');
    fireEvent.click(
      screen.getByRole('button', { name: 'enable-valid-preemption' }),
    );

    expect(setValueSpy).not.toHaveBeenCalledWith(
      ProjectGpuPreemptionFormFields.POLICY,
      GpuPreemptionPolicy.OnPressure,
      { shouldValidate: true, shouldDirty: false },
    );
    expect(setValueSpy).not.toHaveBeenCalledWith(
      ProjectGpuPreemptionFormFields.THRESHOLD,
      10,
      { shouldValidate: true, shouldDirty: false },
    );
    expect(setValueSpy).not.toHaveBeenCalledWith(
      ProjectGpuPreemptionFormFields.GRACE_PERIOD,
      30,
      { shouldValidate: true, shouldDirty: false },
    );
  });
});
