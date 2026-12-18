// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { useQuery } from '@tanstack/react-query';
import { useMemo } from 'react';

import { getFinetunableModels } from '@/lib/app/models';
import type { FinetunableModel } from '@/types/models';

type AdapterCapableBaseModels = {
  models: FinetunableModel[];
  isLoading: boolean;
  error: Error | null;
};

/**
 * Base models a LoRA adapter can be onboarded against.
 *
 * Shares the `['models', 'finetunable']` query key with the LoRAs page's own fetch so React
 * Query de-duplicates the request rather than firing a second one just because this hook mounts
 * inside a modal on the same page.
 */
export function useAdapterCapableBaseModels(): AdapterCapableBaseModels {
  const query = useQuery<FinetunableModel[]>({
    queryKey: ['models', 'finetunable'],
    queryFn: getFinetunableModels,
    // The catalog only changes on an out-of-band event (engine reinstall, chart bump), so reopening
    // the modal must not repeat the chart and hardware lookups behind it.
    staleTime: Infinity,
  });

  const models = useMemo(
    () => (query.data ?? []).filter((model) => model.trainingType === 'lora'),
    [query.data],
  );

  return { models, isLoading: query.isLoading, error: query.error };
}
