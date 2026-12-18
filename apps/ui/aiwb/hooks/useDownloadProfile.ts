// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { useSystemToast } from '@amdenterpriseai/hooks';
import { useTranslation } from 'next-i18next';
import { useCallback, useRef } from 'react';

import { saveProfileYaml } from '@/lib/app/saveProfileYaml';
import type { components } from '@/types/api';

type FetchProfile = () => Promise<
  components['schemas']['InferenceProfileExportResponse']
>;

/**
 * Returns a function that saves the profile its `fetchProfile` argument exports as a YAML file and
 * reports a failure as a toast. The returned function is stable across renders so callers can list it
 * in dependency arrays; `useSystemToast` returns a new `toast` on every render, hence the ref.
 */
export const useDownloadProfile = (): ((
  fetchProfile: FetchProfile,
) => Promise<void>) => {
  const { t } = useTranslation('models');
  const { toast } = useSystemToast();
  const reportError = useRef<(message: string) => void>(() => {});
  reportError.current = (message) =>
    toast.error(t('downloadProfile.error', { message }));
  return useCallback(async (fetchProfile) => {
    try {
      saveProfileYaml(await fetchProfile());
    } catch (error) {
      reportError.current((error as Error).message);
    }
  }, []);
};
