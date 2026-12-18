// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

/**
 * Tracks LoRA folder uploads running in the background so they survive navigation away from the
 * LoRAs page.
 */

import { useSystemToast } from '@amdenterpriseai/hooks';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'next-i18next';
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import type { OnboardLoraSubmission } from '@/components/features/loras/OnboardLoraModal';
import { isCleanupFailed } from '@/lib/app/loraUploadJobStatus';
import {
  cleanUpLoraUpload,
  type LoraUploadOutcome,
  type LoraUploadProgress,
  startLoraUpload,
} from '@/lib/app/loraUploadManager';

export type LoraUploadJobStatus =
  | 'creating'
  | 'uploading'
  | 'cancelling'
  // Cleanup (deleting the artifact) failed, so the artifact may still exist and the row stays with
  // a retry action rather than being hidden as if it were gone. The two statuses differ in what
  // the user did: they asked to cancel, or the upload failed on its own.
  | 'cancellationFailed'
  | 'cleanupFailed';

export type LoraUploadJob = {
  /** Client-generated and stable for the job's whole life; keys UI state and abort controllers. */
  id: string;
  /** The artifact's resource name, known only once creation resolves; used for server calls. */
  artifactName?: string;
  project: string;
  displayName: string;
  status: LoraUploadJobStatus;
  progress: LoraUploadProgress;
  createdAt: string;
};

type LoraUploadsContextValue = {
  jobs: LoraUploadJob[];
  startUpload: (project: string, submission: OnboardLoraSubmission) => void;
  cancelUpload: (id: string) => void;
  /** Re-attempts cleanup for a job left in the `cancellationFailed` or `cleanupFailed` status. */
  retryCleanup: (id: string) => void;
};

const LoraUploadsContext = createContext<LoraUploadsContextValue | undefined>(
  undefined,
);

const ACTIVE_STATUSES = new Set<LoraUploadJobStatus>([
  'creating',
  'uploading',
  'cancelling',
]);

// XHR upload progress fires roughly every 50ms; re-rendering every consumer that often is wasted
// work for a progress readout.
const PROGRESS_UPDATE_INTERVAL_MS = 250;

function nextJobId(): string {
  return `upload-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function throttleProgress(
  apply: (progress: LoraUploadProgress) => void,
): (progress: LoraUploadProgress) => void {
  let lastUpdate = 0;
  return (progress) => {
    const now = Date.now();
    const isComplete = progress.bytesUploaded >= progress.bytesTotal;
    if (!isComplete && now - lastUpdate < PROGRESS_UPDATE_INTERVAL_MS) return;
    lastUpdate = now;
    apply(progress);
  };
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function LoraUploadsProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const { toast } = useSystemToast();
  const { t } = useTranslation('loras', {
    keyPrefix: 'onboard.upload.notifications',
  });
  const [jobs, setJobs] = useState<LoraUploadJob[]>([]);
  const controllersRef = useRef(new Map<string, AbortController>());

  const updateJob = useCallback((id: string, patch: Partial<LoraUploadJob>) => {
    setJobs((prev) =>
      prev.map((job) => (job.id === id ? { ...job, ...patch } : job)),
    );
  }, []);

  const invalidateArtifacts = useCallback(
    (project: string) => {
      queryClient.invalidateQueries({
        queryKey: ['project', project, 'artifacts'],
      });
    },
    [queryClient],
  );

  // Every outcome except `cleanupFailed` has already left storage in its final state: the artifact
  // is either deleted or deliberately kept. `cleanupFailed` keeps the row, with a retry action,
  // because the artifact may still exist.
  const settleJob = useCallback(
    (
      id: string,
      project: string,
      displayName: string,
      outcome: LoraUploadOutcome,
    ) => {
      if (outcome.status === 'cleanupFailed') {
        updateJob(id, {
          status:
            outcome.after === 'cancel' ? 'cancellationFailed' : 'cleanupFailed',
        });
        // A user-initiated cancel has no failure to report beyond the cleanup; any other cause
        // is what the user would otherwise never learn.
        toast.error(
          outcome.after === 'cancel'
            ? t('cancellationFailed', { name: displayName })
            : t('uploadAndCleanupFailed', {
                name: displayName,
                error: errorMessage(outcome.uploadError),
              }),
        );
        return;
      }
      setJobs((prev) => prev.filter((job) => job.id !== id));
      invalidateArtifacts(project);
      switch (outcome.status) {
        case 'completed':
          toast.success(t('success', { name: displayName }));
          break;
        case 'notReady':
          toast.warning(t('notReady', { name: displayName }));
          break;
        case 'failed':
          toast.error(
            t('failed', {
              name: displayName,
              error: errorMessage(outcome.error),
            }),
          );
          break;
        case 'cancelled':
          break;
      }
    },
    [updateJob, invalidateArtifacts, toast, t],
  );

  const runUpload = useCallback(
    async ({
      id,
      project,
      submission,
      displayName,
      signal,
    }: {
      id: string;
      project: string;
      submission: OnboardLoraSubmission;
      displayName: string;
      signal: AbortSignal;
    }) => {
      try {
        const handle = await startLoraUpload(project, submission, {
          signal,
          onProgress: throttleProgress((progress) =>
            updateJob(id, { progress }),
          ),
        });
        // A cancel issued while the artifact was still being created already moved the job to
        // `cancelling`; only a job that is still `creating` advances to `uploading`.
        setJobs((prev) =>
          prev.map((job) =>
            job.id === id
              ? {
                  ...job,
                  artifactName: handle.artifactName,
                  status: job.status === 'creating' ? 'uploading' : job.status,
                }
              : job,
          ),
        );
        settleJob(id, project, displayName, await handle.completion);
      } catch (error) {
        // Only creating the artifact can throw, and nothing exists to clean up then.
        settleJob(id, project, displayName, { status: 'failed', error });
      } finally {
        controllersRef.current.delete(id);
      }
    },
    [updateJob, settleJob],
  );

  const startUpload = useCallback(
    (project: string, submission: OnboardLoraSubmission) => {
      const id = nextJobId();
      // A manifest may carry an empty displayName; the folder name keeps the row readable.
      const displayName =
        submission.createRequest.displayName || submission.folderName;
      const controller = new AbortController();
      controllersRef.current.set(id, controller);
      setJobs((prev) => [
        ...prev,
        {
          id,
          project,
          displayName,
          status: 'creating',
          progress: { bytesUploaded: 0, bytesTotal: submission.totalSizeBytes },
          createdAt: new Date().toISOString(),
        },
      ]);
      void runUpload({
        id,
        project,
        submission,
        displayName,
        signal: controller.signal,
      });
    },
    [runUpload],
  );

  const cancelUpload = useCallback(
    (id: string) => {
      const controller = controllersRef.current.get(id);
      if (!controller) return;
      updateJob(id, { status: 'cancelling' });
      controller.abort();
    },
    [updateJob],
  );

  const retryCleanup = useCallback(
    (id: string) => {
      const job = jobs.find((candidate) => candidate.id === id);
      const artifactName = job?.artifactName;
      if (!job || !isCleanupFailed(job.status) || !artifactName) return;
      updateJob(id, { status: 'cancelling' });
      void (async () => {
        try {
          await cleanUpLoraUpload(job.project, artifactName);
          setJobs((prev) => prev.filter((candidate) => candidate.id !== id));
          invalidateArtifacts(job.project);
        } catch (error) {
          updateJob(id, { status: job.status });
          toast.error(
            t(
              job.status === 'cancellationFailed'
                ? 'retryCancellationFailed'
                : 'retryCleanupFailed',
              { name: job.displayName, error: errorMessage(error) },
            ),
          );
        }
      })();
    },
    [jobs, updateJob, invalidateArtifacts, toast, t],
  );

  const hasActiveJob = jobs.some((job) => ACTIVE_STATUSES.has(job.status));

  useEffect(() => {
    if (!hasActiveJob) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', handler);
    return () => window.removeEventListener('beforeunload', handler);
  }, [hasActiveJob]);

  useEffect(() => {
    if (
      !hasActiveJob ||
      typeof navigator === 'undefined' ||
      !navigator.wakeLock
    ) {
      return;
    }
    let released = false;
    let isRequesting = false;
    let sentinel: WakeLockSentinel | undefined;
    const acquire = () => {
      isRequesting = true;
      navigator.wakeLock
        .request('screen')
        .then((acquired) => {
          if (released) {
            void acquired.release();
          } else {
            sentinel = acquired;
          }
        })
        // Not every browser grants a wake lock (e.g. a hidden tab); the upload still runs, just
        // without protection from the screen sleeping, so there is nothing more to do here.
        .catch(() => {})
        .finally(() => {
          isRequesting = false;
        });
    };
    // The browser drops the lock whenever the tab is hidden, so it has to be asked for again when
    // the user comes back to an upload that is still running.
    const handleVisibilityChange = () => {
      const isHeld = sentinel !== undefined && !sentinel.released;
      if (document.visibilityState === 'visible' && !isHeld && !isRequesting) {
        acquire();
      }
    };
    acquire();
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      released = true;
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      void sentinel?.release();
    };
  }, [hasActiveJob]);

  const value = useMemo<LoraUploadsContextValue>(
    () => ({
      jobs,
      startUpload,
      cancelUpload,
      retryCleanup,
    }),
    [jobs, startUpload, cancelUpload, retryCleanup],
  );

  return (
    <LoraUploadsContext.Provider value={value}>
      {children}
    </LoraUploadsContext.Provider>
  );
}

export function useLoraUploads(): LoraUploadsContextValue {
  const context = useContext(LoraUploadsContext);
  if (!context) {
    throw new Error('useLoraUploads must be used within a LoraUploadsProvider');
  }
  return context;
}
