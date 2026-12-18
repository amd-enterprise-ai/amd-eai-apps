// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { useEffect, useRef, useState } from 'react';

import { useTranslation } from 'next-i18next';

import { useSystemToast } from '@amdenterpriseai/hooks';
import { APIRequestError } from '@amdenterpriseai/utils/app';

import {
  AdapterExportRefusedError,
  exportAdapterArtifact,
} from '@/lib/app/artifacts';

/**
 * How long an adapter's export stays locked after it starts. The browser's own
 * download begins a moment after the probe, so unlocking at once would let a
 * second click start another multi-gigabyte export that the per-pod cap may
 * refuse with only a bare "Failed" in the download manager.
 */
export const EXPORT_COOLDOWN_MS = 5000;

/**
 * Starts adapter exports and reports the outcome in a toast. An adapter whose
 * export is being probed, or has just started, is locked so a double-click
 * cannot start two exports; a refused export unlocks at once so the user can retry.
 */
export const useAdapterExport = (
  projectId: string | null,
): {
  exportAdapter: (name: string) => Promise<void>;
  exportingNames: ReadonlySet<string>;
} => {
  const { t } = useTranslation('loras');
  const { toast } = useSystemToast();
  // The ref answers "is it locked" synchronously, which state cannot do between
  // two clicks in the same render; the state only makes the lock visible.
  const lockedRef = useRef(new Set<string>());
  const timersRef = useRef(new Set<ReturnType<typeof setTimeout>>());
  const isMountedRef = useRef(false);
  const [lockedNames, setLockedNames] = useState<ReadonlySet<string>>(
    new Set(),
  );
  useEffect(() => {
    isMountedRef.current = true;
    const timers = timersRef.current;
    return () => {
      isMountedRef.current = false;
      timers.forEach(clearTimeout);
      timers.clear();
    };
  }, []);
  const setLocked = (name: string, locked: boolean) => {
    if (locked) lockedRef.current.add(name);
    else lockedRef.current.delete(name);
    if (isMountedRef.current) setLockedNames(new Set(lockedRef.current));
  };
  const unlockAfterCooldown = (name: string) => {
    if (!isMountedRef.current) return;
    const timer = setTimeout(() => {
      timersRef.current.delete(timer);
      setLocked(name, false);
    }, EXPORT_COOLDOWN_MS);
    timersRef.current.add(timer);
  };
  const refusalMessage = (error: unknown): string => {
    if (!(error instanceof APIRequestError)) {
      return t('actions.export.notification.error');
    }
    // A refusal can arrive with no reason at all (an empty body behind HTTP/2,
    // where the status text is empty too), and an empty message would leave the
    // toast blank or reduced to the retry hint.
    const reason =
      error.message.trim() || t('actions.export.notification.error');
    if (
      error instanceof AdapterExportRefusedError &&
      error.retryAfterSeconds !== undefined
    ) {
      const hint = t('actions.export.notification.retryAfter', {
        count: error.retryAfterSeconds,
      });
      return `${reason} ${hint}`;
    }
    return reason;
  };
  const exportAdapter = async (name: string): Promise<void> => {
    if (!projectId || lockedRef.current.has(name)) return;
    setLocked(name, true);
    try {
      await exportAdapterArtifact(projectId, name);
    } catch (error) {
      setLocked(name, false);
      toast.error(refusalMessage(error));
      return;
    }
    toast.success(t('actions.export.notification.started'));
    unlockAfterCooldown(name);
  };
  return {
    exportAdapter,
    exportingNames: lockedNames,
  };
};
