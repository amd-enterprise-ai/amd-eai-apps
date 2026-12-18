// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { useTranslation } from 'next-i18next';

import { ConfirmationModal } from '@amdenterpriseai/components';

import { useLoraUploads } from '@/contexts/LoraUploadsContext';

type Props = {
  /** The upload awaiting cancellation confirmation; the modal is closed while undefined. */
  jobId: string | undefined;
  onClose: () => void;
};

export function CancelLoraUploadModal({ jobId, onClose }: Props) {
  const { t } = useTranslation('loras', {
    keyPrefix: 'onboard.upload.cancel.confirmation',
  });
  const { jobs, cancelUpload } = useLoraUploads();
  const job = jobs.find((candidate) => candidate.id === jobId);

  if (!job) return null;

  return (
    <ConfirmationModal
      confirmationButtonColor="danger"
      confirmationButtonText={t('confirm')}
      description={t('description', { name: job.displayName })}
      title={t('title')}
      isOpen
      loading={false}
      onConfirm={() => {
        cancelUpload(job.id);
        onClose();
      }}
      onClose={onClose}
    />
  );
}
