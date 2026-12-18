// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { useAdapterCapableBaseModels } from '@/hooks/useAdapterCapableBaseModels';
import { getFinetunableModels } from '@/lib/app/models';
import type { FinetunableModel } from '@/types/models';

vi.mock('@/lib/app/models', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/app/models')>()),
  getFinetunableModels: vi.fn(),
}));

const wrapper =
  (client: QueryClient) =>
  ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );

const newClient = () =>
  new QueryClient({ defaultOptions: { queries: { retryDelay: 0 } } });

const buildModel = (
  canonicalName: string,
  trainingType: FinetunableModel['trainingType'],
): FinetunableModel => ({
  canonicalName,
  trainingType,
  gpuCount: null,
  compatibleAccelerators: [],
  compatibleAcceleratorNames: [],
  hfTokenRequired: false,
  hyperparameters: {
    batchSize: null,
    epochs: null,
    learningRate: null,
    lora: null,
  },
});

describe('useAdapterCapableBaseModels', () => {
  it('returns only lora-trainable base models', async () => {
    vi.mocked(getFinetunableModels).mockResolvedValue([
      buildModel('org/full-only-model', 'full'),
      buildModel('org/lora-model', 'lora'),
    ]);

    const { result } = renderHook(() => useAdapterCapableBaseModels(), {
      wrapper: wrapper(newClient()),
    });

    await waitFor(() => {
      expect(result.current.models).toEqual([
        buildModel('org/lora-model', 'lora'),
      ]);
    });
  });

  it('shares one request with a second consumer of the LoRAs page query key', async () => {
    vi.mocked(getFinetunableModels).mockResolvedValue([
      buildModel('org/lora-model', 'lora'),
    ]);
    const client = newClient();
    const useFinetunablePageQuery = () =>
      useQuery({
        queryKey: ['models', 'finetunable'],
        queryFn: getFinetunableModels,
      });

    // Mounts both the LoRAs page's own query and this hook against the same client, as they
    // would be when the onboarding modal opens on top of the already-rendered page.
    renderHook(() => useFinetunablePageQuery(), { wrapper: wrapper(client) });
    const { result } = renderHook(() => useAdapterCapableBaseModels(), {
      wrapper: wrapper(client),
    });

    await waitFor(() => {
      expect(result.current.models).toEqual([
        buildModel('org/lora-model', 'lora'),
      ]);
    });
    expect(getFinetunableModels).toHaveBeenCalledTimes(1);
  });

  it('does not fetch again when mounted after the page query has settled', async () => {
    vi.mocked(getFinetunableModels).mockClear();
    vi.mocked(getFinetunableModels).mockResolvedValue([
      buildModel('org/lora-model', 'lora'),
    ]);
    const client = newClient();
    const pageQuery = renderHook(
      () =>
        useQuery({
          queryKey: ['models', 'finetunable'],
          queryFn: getFinetunableModels,
        }),
      { wrapper: wrapper(client) },
    );
    await waitFor(() => expect(pageQuery.result.current.isSuccess).toBe(true));

    // The modal opens only after the page's catalog request has already finished.
    const { result } = renderHook(() => useAdapterCapableBaseModels(), {
      wrapper: wrapper(client),
    });

    expect(result.current.models).toEqual([
      buildModel('org/lora-model', 'lora'),
    ]);
    expect(getFinetunableModels).toHaveBeenCalledTimes(1);
  });

  it('surfaces a failed catalog fetch instead of an empty model list alone', async () => {
    vi.mocked(getFinetunableModels).mockRejectedValue(
      new Error('catalog unavailable'),
    );

    const { result } = renderHook(() => useAdapterCapableBaseModels(), {
      wrapper: wrapper(
        new QueryClient({
          defaultOptions: { queries: { retry: false } },
        }),
      ),
    });

    await waitFor(() => {
      expect(result.current.error).toEqual(new Error('catalog unavailable'));
    });
    expect(result.current.models).toEqual([]);
  });

  it('reports a loading state before the catalog resolves', () => {
    vi.mocked(getFinetunableModels).mockReturnValue(new Promise(() => {}));

    const { result } = renderHook(() => useAdapterCapableBaseModels(), {
      wrapper: wrapper(newClient()),
    });

    expect(result.current.isLoading).toBe(true);
    expect(result.current.models).toEqual([]);
  });
});
