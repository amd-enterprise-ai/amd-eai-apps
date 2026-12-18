// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  ActionButton,
  Popover,
  ProgressCircle,
} from '@amdenterpriseai/components';
import { displayBytesInOptimalUnit } from '@amdenterpriseai/utils/app';
import { IconCloudUpload, IconX } from '@tabler/icons-react';
import { useTranslation } from 'next-i18next';
import { useEffect, useRef, useState } from 'react';

import { CancelLoraUploadModal } from '@/components/features/loras/CancelLoraUploadModal';
import {
  type LoraUploadJob,
  useLoraUploads,
} from '@/contexts/LoraUploadsContext';
import { isCleanupFailed } from '@/lib/app/loraUploadJobStatus';

function UploadRow({
  job,
  onCancel,
  onRetry,
}: {
  job: LoraUploadJob;
  onCancel: () => void;
  onRetry: () => void;
}) {
  const { t } = useTranslation('loras');
  const isCancelling = job.status === 'cancelling';
  const statusText =
    job.status === 'cancellationFailed' || job.status === 'cleanupFailed'
      ? t(`onboard.upload.status.${job.status}`)
      : isCancelling
        ? t('onboard.upload.status.cancelling')
        : t('onboard.upload.progress', {
            uploaded: displayBytesInOptimalUnit(job.progress.bytesUploaded),
            total: displayBytesInOptimalUnit(job.progress.bytesTotal),
          });
  return (
    <div
      className="flex items-center justify-between gap-3"
      data-testid="lora-upload-chip"
    >
      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="truncate text-sm">{job.displayName}</span>
        <span
          className={`text-xs ${isCancelling ? 'text-danger' : 'text-muted'}`}
        >
          {statusText}
        </span>
      </div>
      {isCleanupFailed(job.status) ? (
        <ActionButton tertiary size="sm" onPress={onRetry}>
          {t('onboard.upload.actions.retryCleanup')}
        </ActionButton>
      ) : job.status !== 'cancelling' ? (
        <ActionButton
          tertiary
          size="sm"
          icon={<IconX size={14} />}
          aria-label={t('onboard.upload.cancel.action')}
          onPress={onCancel}
        />
      ) : null}
    </div>
  );
}

/**
 * Decides how the trigger ring looks. Jobs whose cleanup failed are ignored: nothing is
 * transferring for them and their progress is stale. The ring spins while no upload is
 * transferring (still preparing, or only being cancelled) because there is nothing to measure,
 * and turns red when every remaining upload is being cancelled. The percentage is weighted by
 * bytes, and a job being cancelled is left out because it is being torn down.
 */
function ringAppearance(jobs: LoraUploadJob[]): {
  color: 'accent' | 'danger';
  isIndeterminate: boolean;
  value: number;
} {
  const active = jobs.filter((job) => !isCleanupFailed(job.status));
  const live = active.filter((job) => job.status !== 'cancelling');
  const total = live.reduce((sum, job) => sum + job.progress.bytesTotal, 0);
  const uploaded = live.reduce(
    (sum, job) => sum + job.progress.bytesUploaded,
    0,
  );
  return {
    color: active.length > 0 && live.length === 0 ? 'danger' : 'accent',
    isIndeterminate:
      active.length > 0 && !active.some((job) => job.status === 'uploading'),
    value: total === 0 ? 0 : Math.min(100, (uploaded / total) * 100),
  };
}

/** Toolbar button for LoRA uploads running in the background; opens a list of them below it. */
export function LoraUploadIndicator() {
  const { t } = useTranslation('loras');
  const { jobs, retryCleanup } = useLoraUploads();
  const [isOpen, setIsOpen] = useState(false);
  const [pendingCancelId, setPendingCancelId] = useState<string>();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const hasJobs = jobs.length > 0;

  // Without this, the list would reopen by itself when the next upload starts.
  useEffect(() => {
    if (!hasJobs) setIsOpen(false);
  }, [hasJobs]);

  if (!hasJobs) return null;

  const ring = ringAppearance(jobs);

  return (
    <>
      <ActionButton
        ref={triggerRef}
        tertiary
        icon={
          <ProgressCircle
            value={ring.value}
            isIndeterminate={ring.isIndeterminate}
            color={ring.color}
            size="lg"
            // Button styles force every nested svg to 16px with margins, which squashes the ring.
            className="[&_[data-slot=progress-circle-track]]:!m-0 [&_[data-slot=progress-circle-track]]:!size-9 [&_.tabler-icon]:!m-0 [&_.tabler-icon]:!size-[18px]"
            aria-label={t('onboard.upload.overallProgressLabel')}
          >
            <IconCloudUpload size={18} />
          </ProgressCircle>
        }
        aria-label={t('onboard.upload.status.uploading')}
        aria-expanded={isOpen}
        data-testid="lora-upload-trigger"
        onPress={() => setIsOpen((open) => !open)}
      />
      <Popover isOpen={isOpen} onOpenChange={setIsOpen}>
        <Popover.Content triggerRef={triggerRef} placement="bottom end">
          <Popover.Dialog aria-label={t('onboard.upload.status.uploading')}>
            <div
              className="flex w-72 flex-col gap-3 p-1"
              data-testid="lora-upload-indicator"
            >
              {jobs.map((job) => (
                <UploadRow
                  key={job.id}
                  job={job}
                  onCancel={() => {
                    // The popover renders at z-index 100000, above the modal backdrop (z-50), so it
                    // must close before the confirmation opens or both show at once.
                    setIsOpen(false);
                    setPendingCancelId(job.id);
                  }}
                  onRetry={() => retryCleanup(job.id)}
                />
              ))}
            </div>
          </Popover.Dialog>
        </Popover.Content>
      </Popover>
      <CancelLoraUploadModal
        jobId={pendingCancelId}
        onClose={() => setPendingCancelId(undefined)}
      />
    </>
  );
}
