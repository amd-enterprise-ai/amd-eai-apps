// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { useServiceCapability } from '@/hooks/useServiceCapability';
import { listCustomModels } from '@/lib/app/custom-models';
import {
  type AggregatedAIM,
  type AIMService,
  NAMESPACE_AIM_MODEL_LABEL,
} from '@/types/aims';

vi.mock('@/lib/app/custom-models', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/app/custom-models')>()),
  listCustomModels: vi.fn(),
}));

const newClient = () =>
  new QueryClient({ defaultOptions: { queries: { retry: false } } });

const wrapper =
  (client: QueryClient) =>
  ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );

const whisperService = {
  id: 'svc-whisper',
  metadata: {
    name: 'svc-whisper',
    labels: { [NAMESPACE_AIM_MODEL_LABEL]: 'true' },
    annotations: {},
  },
  spec: { model: { name: 'whisper-custom' } },
} as unknown as AIMService;

const whisperModel = {
  repository: 'whisper-custom',
  aggregated: { capability: 'transcription' },
} as unknown as AggregatedAIM;

const renderCapability = () =>
  renderHook(
    () =>
      useServiceCapability({
        services: [whisperService],
        project: 'p1',
        parsedAIMs: [],
      }),
    { wrapper: wrapper(newClient()) },
  );

describe('useServiceCapability', () => {
  it('leaves a custom deployment unresolved until the custom models first load', async () => {
    vi.mocked(listCustomModels).mockRejectedValue(new Error('unavailable'));

    const { result } = renderCapability();

    await waitFor(() => expect(listCustomModels).toHaveBeenCalled());
    expect(result.current.getServiceCapability(whisperService)).toBeUndefined();
  });

  it('keeps the last classification when a refetch fails', async () => {
    // A transient error must not hide every custom deployment's actions when a
    // classification is already known.
    vi.mocked(listCustomModels).mockResolvedValueOnce([whisperModel]);
    const { result } = renderCapability();
    await waitFor(() =>
      expect(result.current.getServiceCapability(whisperService)).toBe(
        'transcription',
      ),
    );

    vi.mocked(listCustomModels).mockRejectedValueOnce(new Error('blip'));
    await act(async () => {
      result.current.refetch();
    });
    await waitFor(() => expect(result.current.isFetching).toBe(false));

    expect(listCustomModels).toHaveBeenCalledTimes(2);
    expect(result.current.getServiceCapability(whisperService)).toBe(
      'transcription',
    );
  });
});
