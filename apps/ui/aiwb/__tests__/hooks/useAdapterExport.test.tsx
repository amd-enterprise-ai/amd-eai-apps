// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, renderHook } from '@testing-library/react';
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type Mock,
  vi,
} from 'vitest';

import { EXPORT_COOLDOWN_MS, useAdapterExport } from '@/hooks/useAdapterExport';
import {
  AdapterExportRefusedError,
  exportAdapterArtifact,
} from '@/lib/app/artifacts';

const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: { success: mockToastSuccess, error: mockToastError },
  }),
}));

vi.mock('@/lib/app/artifacts', async (importOriginal) => ({
  AdapterExportRefusedError: (
    await importOriginal<typeof import('@/lib/app/artifacts')>()
  ).AdapterExportRefusedError,
  exportAdapterArtifact: vi.fn(),
}));

describe('useAdapterExport', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
    (exportAdapterArtifact as Mock).mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('locks an adapter from the moment its export starts until the cooldown ends', async () => {
    const { result } = renderHook(() => useAdapterExport('project1'));

    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });
    expect(result.current.exportingNames.has('adapter-1')).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(EXPORT_COOLDOWN_MS);
    });

    expect(result.current.exportingNames.has('adapter-1')).toBe(false);
  });

  it('starts only one export for two presses in the same render', async () => {
    const { result } = renderHook(() => useAdapterExport('project1'));

    await act(async () => {
      await Promise.all([
        result.current.exportAdapter('adapter-1'),
        result.current.exportAdapter('adapter-1'),
      ]);
    });

    expect(exportAdapterArtifact).toHaveBeenCalledTimes(1);
  });

  it('leaves no timer running once unmounted during the cooldown', async () => {
    const { result, unmount } = renderHook(() => useAdapterExport('project1'));
    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });
    expect(vi.getTimerCount()).toBe(1);

    unmount();

    expect(vi.getTimerCount()).toBe(0);
  });

  it('starts no cooldown when unmounted while the export was still being checked', async () => {
    let finishProbe: () => void = () => {};
    (exportAdapterArtifact as Mock).mockReturnValue(
      new Promise<void>((resolve) => {
        finishProbe = resolve;
      }),
    );
    const { result, unmount } = renderHook(() => useAdapterExport('project1'));
    let pending: Promise<void> = Promise.resolve();
    act(() => {
      pending = result.current.exportAdapter('adapter-1');
    });

    unmount();
    finishProbe();
    await pending;

    expect(vi.getTimerCount()).toBe(0);
  });

  it('shows the reason the API gave for refusing the export', async () => {
    (exportAdapterArtifact as Mock).mockRejectedValue(
      new AdapterExportRefusedError("Artifact 'adapter-1' is not ready.", 409),
    );
    const { result } = renderHook(() => useAdapterExport('project1'));

    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });

    expect(mockToastError).toHaveBeenCalledWith(
      "Artifact 'adapter-1' is not ready.",
    );
    expect(result.current.exportingNames.has('adapter-1')).toBe(false);
  });

  it('adds the wait hint to the reason for a busy refusal', async () => {
    (exportAdapterArtifact as Mock).mockRejectedValue(
      new AdapterExportRefusedError('Too many exports.', 429, 30),
    );
    const { result } = renderHook(() => useAdapterExport('project1'));

    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });

    expect(mockToastError).toHaveBeenCalledWith(
      'Too many exports. actions.export.notification.retryAfter',
    );
  });

  it('falls back to its own text when a refusal comes with no reason', async () => {
    (exportAdapterArtifact as Mock).mockRejectedValue(
      new AdapterExportRefusedError('', 409),
    );
    const { result } = renderHook(() => useAdapterExport('project1'));

    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });

    expect(mockToastError).toHaveBeenCalledWith(
      'actions.export.notification.error',
    );
  });

  it('never opens a busy refusal with only the wait hint', async () => {
    (exportAdapterArtifact as Mock).mockRejectedValue(
      new AdapterExportRefusedError('', 429, 30),
    );
    const { result } = renderHook(() => useAdapterExport('project1'));

    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });

    expect(mockToastError).toHaveBeenCalledWith(
      'actions.export.notification.error actions.export.notification.retryAfter',
    );
  });

  it('does nothing without an active project', async () => {
    const { result } = renderHook(() => useAdapterExport(null));

    await act(async () => {
      await result.current.exportAdapter('adapter-1');
    });

    expect(exportAdapterArtifact).not.toHaveBeenCalled();
  });
});
