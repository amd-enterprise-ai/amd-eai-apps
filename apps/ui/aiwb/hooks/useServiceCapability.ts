// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { useQuery } from '@tanstack/react-query';
import { useCallback, useMemo } from 'react';

import {
  getModelCapability,
  type InferenceCapability,
  resolveAIMServiceDisplay,
} from '@/lib/app/aims';
import { listCustomModels } from '@/lib/app/custom-models';
import {
  customModelServiceCapabilities,
  customModelServices,
} from '@/lib/app/custom-profiles';
import type { AggregatedAIM, AIMService, ParsedAIM } from '@/types/aims';

/**
 * Resolves what each deployment in `services` serves.
 *
 * Catalog deployments are classified from their catalog tags in `parsedAIMs`.
 * Custom-model deployments are classified by the capability their model was
 * onboarded with, which only the custom-models list carries, so until that list
 * has first loaded, or when the deployment's model is not in it, their
 * capability is `undefined`.
 * Callers must not offer chat or a Connect snippet for an unresolved
 * deployment: guessing chat would point a speech-to-text deployment at chat
 * completions.
 */
export const useServiceCapability = ({
  services,
  project,
  parsedAIMs,
}: {
  services: AIMService[];
  project: string | null | undefined;
  parsedAIMs: ParsedAIM[];
}) => {
  const customServiceIds = useMemo(
    () =>
      new Set(
        customModelServices(services)
          .map((service) => service.id)
          .filter((id): id is string => !!id),
      ),
    [services],
  );
  const hasCustomServices = customServiceIds.size > 0;
  const customModelsQuery = useQuery<AggregatedAIM[]>({
    queryKey: ['project', project, 'custom-models'],
    queryFn: () => listCustomModels(project!),
    enabled: !!project && hasCustomServices,
  });
  const { data: customModels, isFetching, refetch } = customModelsQuery;
  const customCapabilities = useMemo(
    () => customModelServiceCapabilities(services, customModels ?? []),
    [services, customModels],
  );

  const getServiceCapability = useCallback(
    (service: AIMService): InferenceCapability | undefined => {
      if (service.id && customServiceIds.has(service.id)) {
        // Unresolved until a list has arrived. A failed refetch keeps the last
        // list, and its classification is better than none: a model's tags
        // rarely change, while dropping it would hide every custom deployment's
        // actions on a transient error.
        return customModels ? customCapabilities.get(service.id) : undefined;
      }
      return getModelCapability(
        resolveAIMServiceDisplay(service, parsedAIMs).tags,
      );
    },
    [customServiceIds, customModels, customCapabilities, parsedAIMs],
  );

  const refetchCapabilities = useCallback(() => {
    if (project && hasCustomServices) void refetch();
  }, [project, hasCustomServices, refetch]);

  return {
    getServiceCapability,
    isFetching: hasCustomServices && isFetching,
    refetch: refetchCapabilities,
  };
};
