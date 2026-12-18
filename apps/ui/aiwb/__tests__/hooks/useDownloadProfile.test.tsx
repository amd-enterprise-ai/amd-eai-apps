// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useDownloadProfile } from '@/hooks/useDownloadProfile';
import { saveProfileYaml } from '@/lib/app/saveProfileYaml';

const mockToastError = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key}|${Object.values(options).join('|')}` : key,
  }),
}));

// A new toast object per render mirrors the real hook, which is why the download function must not
// depend on it.
vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { error: mockToastError } }),
}));

vi.mock('@/lib/app/saveProfileYaml', () => ({ saveProfileYaml: vi.fn() }));

describe('useDownloadProfile', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('saves the exported profile and stays quiet', async () => {
    const exported = { profileName: 'profile-1', content: 'a: 1\n' };
    const { result } = renderHook(() => useDownloadProfile());

    await act(async () => {
      await result.current(() => Promise.resolve(exported));
    });

    expect(saveProfileYaml).toHaveBeenCalledWith(exported);
    expect(mockToastError).not.toHaveBeenCalled();
  });

  it('tells the user why the export failed and saves nothing', async () => {
    const { result } = renderHook(() => useDownloadProfile());

    await act(async () => {
      await result.current(() => Promise.reject(new Error('not found')));
    });

    expect(mockToastError).toHaveBeenCalledWith(
      'downloadProfile.error|not found',
    );
    expect(saveProfileYaml).not.toHaveBeenCalled();
  });

  it('returns the same function on every render', () => {
    const { result, rerender } = renderHook(() => useDownloadProfile());
    const first = result.current;

    rerender();

    expect(result.current).toBe(first);
  });
});
