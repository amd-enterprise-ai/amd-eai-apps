// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  AIM_PROFILE_TYPE_OPTIMIZED,
  type AIMClusterProfile,
} from '@/types/aims';

export type DeployAIMFormValues = {
  model: string;
  displayName?: string;
  hfTokenSecretName?: string;
  /** Comma-joined while editing (FormSelect multi-select); an array once parsed. */
  imagePullSecrets?: string | string[];
  personalizationEnabled?: boolean;
  adapters?: string[];
  maxLoraRank?: string;
  performanceMode: PerformanceMode;
  autoscalingEnabled: boolean;
  minReplicas?: number;
  maxReplicas?: number;
  metricQuery?: string;
  operationOverTime?: string;
  targetType?: string;
  targetValue?: number;
  optimizationClass?: string;
  gpuModel?: string;
  precision?: string;
  gpuCount?: string;
  profileName?: string;
  /** Raw text of a full profile YAML the user picked; sent as-is. */
  profileYaml?: string;
  profileYamlFileName?: string;
};

export type AdvancedProfileOptions = {
  optimizationClasses: string[];
  gpuModels: string[];
  precisions: string[];
  gpuCounts: string[];
  profiles: AIMClusterProfile[];
};

export const PERFORMANCE_MODE_ADVANCED = 'advanced';

/** Offered in this order, so the first one a model publishes is its default. */
export const PERFORMANCE_METRICS = ['latency', 'throughput'] as const;

export type PerformanceMode =
  | (typeof PERFORMANCE_METRICS)[number]
  | typeof PERFORMANCE_MODE_ADVANCED;

/**
 * The current mode when the ready profiles still publish it, otherwise the
 * first metric they do publish, otherwise advanced — which pins nothing and
 * leaves the engine to pick from whatever is ready.
 */
export const resolveAvailablePerformanceMode = (
  current: PerformanceMode,
  metricsStatusMap: Record<string, boolean>,
): PerformanceMode => {
  const isPublished = (metric: string) =>
    metricsStatusMap[metric] !== undefined;
  if (current === PERFORMANCE_MODE_ADVANCED || isPublished(current)) {
    return current;
  }
  return PERFORMANCE_METRICS.find(isPublished) ?? PERFORMANCE_MODE_ADVANCED;
};

export function getMetricsStatusMap(
  readyProfiles: AIMClusterProfile[],
): Record<string, boolean> {
  const result: Record<string, boolean> = {};
  for (const profile of readyProfiles) {
    const metric = profile.spec?.metric;
    if (metric == null) continue;
    const metricKey = String(metric);
    const isOptimized = profile.spec?.type === AIM_PROFILE_TYPE_OPTIMIZED;
    result[metricKey] = result[metricKey] || isOptimized;
  }
  return result;
}
