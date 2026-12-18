// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  FormInput,
  FormSlider,
  FormSwitch,
  Wizard,
} from '@amdenterpriseai/components';
import type { UseFormReturn } from 'react-hook-form';
import { useTranslation } from 'next-i18next';
import { z } from 'zod';

import ResourceAllocationInformer from '@/components/features/catalog/ResourceAllocationInformer';

import type { DeployWorkspaceFormValues } from '../types';

type ResourceAllocation = {
  gpus: number;
  memoryPerGpu: number;
  cpuPerGpu: number;
};

export type AvailableResources = {
  gpus: number;
  memory: number;
  cpu: number;
};

/**
 * The most of a cluster-wide total that each of `gpus` GPUs can be given
 * without the request exceeding it, but never below the sliders' minimum of 1.
 */
export const maxPerGpu = (total: number, gpus: number) =>
  Math.max(Math.floor(total / Math.max(gpus, 1)), 1);

/**
 * The resources a deployment requests: the required resources unless the user
 * customized them. `available` is the cluster's capacity once it is known.
 * Customized values are seeded from the required resources before it loads,
 * so they can exceed the slider ranges; capping them here keeps the request
 * and the totals equal to what the sliders show.
 */
export const resolveResourceAllocation = (
  values: Pick<
    DeployWorkspaceFormValues,
    'customizeResources' | 'gpus' | 'memoryPerGpu' | 'cpuPerGpu'
  >,
  requiredResources: ResourceAllocation,
  available?: AvailableResources,
): ResourceAllocation => {
  if (!values.customizeResources) {
    return requiredResources;
  }
  const requested = {
    gpus: values.gpus ?? requiredResources.gpus,
    memoryPerGpu: values.memoryPerGpu ?? requiredResources.memoryPerGpu,
    cpuPerGpu: values.cpuPerGpu ?? requiredResources.cpuPerGpu,
  };
  if (!available) {
    return requested;
  }
  const gpus = Math.min(requested.gpus, available.gpus);
  return {
    gpus,
    memoryPerGpu: Math.min(
      requested.memoryPerGpu,
      maxPerGpu(available.memory, gpus),
    ),
    cpuPerGpu: Math.min(requested.cpuPerGpu, maxPerGpu(available.cpu, gpus)),
  };
};

export const createTargetStepSchema = (t: (key: string) => string) =>
  z.object({
    displayName: z
      .string()
      .trim()
      .min(1, {
        message: t('deployModal.settings.displayName.emptyNameError'),
      })
      .max(128),
    customizeResources: z.boolean(),
    gpus: z.number().int().optional(),
    memoryPerGpu: z.number().int().optional(),
    cpuPerGpu: z.number().int().optional(),
  });

type TargetStepFieldsProps = {
  form: UseFormReturn<DeployWorkspaceFormValues>;
  requiredResources: ResourceAllocation;
  allocation: ResourceAllocation;
  availableResources: AvailableResources;
  enableResourceAllocation: boolean;
  isLoadingClusterResources: boolean;
  /** Without the cluster's capacity there are no slider ranges to customize within. */
  hasClusterCapacity: boolean;
  allocationCalculationNotReady: boolean;
};

export const TargetStepFields = ({
  form,
  requiredResources,
  allocation,
  availableResources,
  enableResourceAllocation,
  isLoadingClusterResources,
  hasClusterCapacity,
  allocationCalculationNotReady,
}: TargetStepFieldsProps) => {
  const { t } = useTranslation('catalog');
  const customizeResources = form.watch('customizeResources');
  const maxMemoryPerGpu = maxPerGpu(availableResources.memory, allocation.gpus);
  const maxCpuPerGpu = maxPerGpu(availableResources.cpu, allocation.gpus);

  return (
    <>
      <FormInput
        name="displayName"
        form={form}
        aria-label={t('deployModal.settings.displayName.label')}
        label={t('deployModal.settings.displayName.label')}
        placeholder={t('deployModal.settings.displayName.placeholder')}
        isRequired
        maxLength={128}
      />

      <FormSwitch
        form={form}
        name="customizeResources"
        data-testid="customize-resources-toggle"
        isDisabled={!hasClusterCapacity || !enableResourceAllocation}
      >
        {t('deployModal.settings.resourceAllocation.label')}
      </FormSwitch>
      {customizeResources ? (
        <div className="flex flex-col gap-4">
          <FormSlider
            form={form}
            name="gpus"
            key={`gpus-slider-${requiredResources.gpus}`}
            data-testid="resource-allocation-gpus-slider"
            label={t('deployModal.settings.resourceAllocation.gpuCount')}
            isDisabled={allocationCalculationNotReady}
            maxValue={availableResources.gpus}
            minValue={0}
            step={1}
            getValue={(value) =>
              t('deployModal.settings.resourceAllocation.gpuCountValue', {
                value,
                maxValue: availableResources.gpus,
              })
            }
            marks={[
              {
                value: requiredResources.gpus,
                label: t('deployModal.settings.resourceAllocation.req'),
              },
            ]}
          />
          <FormSlider
            form={form}
            name="memoryPerGpu"
            key={`memoryPerGpu-slider-${requiredResources.memoryPerGpu}`}
            data-testid="resource-allocation-memoryPerGpu-slider"
            label={t('deployModal.settings.resourceAllocation.systemMemory')}
            isDisabled={allocationCalculationNotReady}
            maxValue={maxMemoryPerGpu}
            minValue={1}
            step={1}
            getValue={(item) =>
              t('deployModal.settings.resourceAllocation.systemMemoryValue', {
                value: item,
                maxValue: maxMemoryPerGpu,
              })
            }
            marks={[
              {
                value: requiredResources.memoryPerGpu,
                label: t('deployModal.settings.resourceAllocation.req'),
              },
            ]}
          />
          <FormSlider
            form={form}
            name="cpuPerGpu"
            key={`cpuPerGpu-slider-${requiredResources.cpuPerGpu}`}
            data-testid="resource-allocation-cpuPerGpu-slider"
            label={t('deployModal.settings.resourceAllocation.cpuCoreCount')}
            isDisabled={allocationCalculationNotReady}
            maxValue={maxCpuPerGpu}
            minValue={1}
            step={1}
            getValue={(item) =>
              t('deployModal.settings.resourceAllocation.cpuCoreCountValue', {
                value: item,
                maxValue: maxCpuPerGpu,
              })
            }
            marks={[
              {
                value: requiredResources.cpuPerGpu,
                label: t('deployModal.settings.resourceAllocation.req'),
              },
            ]}
          />
        </div>
      ) : null}
      <ResourceAllocationInformer
        isLoading={isLoadingClusterResources}
        currentResources={allocation}
        quota={undefined}
        requiredResources={requiredResources}
      />
    </>
  );
};

type TargetStepSummaryProps = {
  data: DeployWorkspaceFormValues;
  allocation: ResourceAllocation;
};

export const TargetStepSummary = ({
  data,
  allocation,
}: TargetStepSummaryProps) => {
  const { t } = useTranslation('catalog');

  const gpuMultiplier = Math.max(allocation.gpus, 1);
  const allocationSummary = t('deployModal.summary.allocationSummary', {
    gpuCount: allocation.gpus,
    cpuCount: gpuMultiplier * allocation.cpuPerGpu,
    ramGb: gpuMultiplier * allocation.memoryPerGpu,
  });

  return (
    <>
      <Wizard.SummaryRow
        label={t('deployModal.summary.displayName')}
        value={data.displayName}
      />
      <Wizard.SummaryRow
        label={t('deployModal.summary.resourceAllocation')}
        value={
          data.customizeResources
            ? t('deployModal.summary.customResources')
            : t('deployModal.summary.defaultResources')
        }
      />
      <Wizard.SummaryRow
        label={t('deployModal.summary.allocation')}
        value={allocationSummary}
      />
    </>
  );
};
