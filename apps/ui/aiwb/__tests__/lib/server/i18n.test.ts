// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { beforeEach, describe, expect, it, vi } from 'vitest';

const getBasePageTranslations = vi.hoisted(() => vi.fn());

vi.mock('@amdenterpriseai/utils/server/i18n', () => ({
  getPageTranslations: getBasePageTranslations,
}));

import { getPageTranslations } from '@/lib/server/i18n';

describe('getPageTranslations', () => {
  beforeEach(() => {
    getBasePageTranslations.mockReset();
    getBasePageTranslations.mockResolvedValue({});
  });

  it('always includes the namespace used by the app-shell upload indicator', async () => {
    await getPageTranslations('en', ['models']);

    expect(getBasePageTranslations).toHaveBeenCalledWith('en', [
      'loras',
      'models',
    ]);
  });

  it('serializes the shell namespace even when the page requests none', async () => {
    await getPageTranslations('en');

    expect(getBasePageTranslations).toHaveBeenCalledWith('en', ['loras']);
  });
});
