// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { z } from 'zod';

import {
  gpuPreemptionConfigFromFormData,
  gpuPreemptionConfigToFormFields,
  refineGpuPreemptionFormData,
} from '@/components/features/projects/gpu-preemption-form';
import { CREATE_PROJECT_GPU_PREEMPTION_DEFAULTS } from '@/components/features/projects/constants';
import { GpuPreemptionPolicy } from '@/types/enums/gpu-preemption-policy';
import { ProjectGpuPreemptionFormFields } from '@/types/enums/project-form-fields';

describe('gpu-preemption-form helpers', () => {
  it('uses default grace period when enabled config has null gracePeriod', () => {
    const result = gpuPreemptionConfigToFormFields({
      enabled: true,
      policy: GpuPreemptionPolicy.OnPressure,
      threshold: 42,
      gracePeriod: null as any,
    });

    expect(result[ProjectGpuPreemptionFormFields.ENABLED]).toBe(true);
    expect(result[ProjectGpuPreemptionFormFields.GRACE_PERIOD]).toBe(
      CREATE_PROJECT_GPU_PREEMPTION_DEFAULTS.gracePeriod,
    );
  });

  it('builds disabled config when toggle is off', () => {
    const result = gpuPreemptionConfigFromFormData({
      [ProjectGpuPreemptionFormFields.ENABLED]: false,
    } as any);
    expect(result.enabled).toBe(false);
  });

  it('adds validation issues for invalid threshold and grace when enabled', () => {
    const ctx = {
      addIssue: vi.fn(),
    } as unknown as z.RefinementCtx;
    const t = (k: string) => k;

    refineGpuPreemptionFormData(
      {
        [ProjectGpuPreemptionFormFields.ENABLED]: true,
        [ProjectGpuPreemptionFormFields.POLICY]: undefined,
        [ProjectGpuPreemptionFormFields.THRESHOLD]: 101,
        [ProjectGpuPreemptionFormFields.GRACE_PERIOD]: 10,
      } as any,
      ctx,
      t as any,
    );

    expect((ctx.addIssue as any).mock.calls.length).toBeGreaterThanOrEqual(3);
  });
});
