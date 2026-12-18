// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { Card, CardBody, NoDataDisplay, cn } from '@amdenterpriseai/components';
import { useTranslation } from 'next-i18next';

import { LoraMetadataLine } from '@/components/features/loras/LoraMetadataLine';
import { DetailsField } from '@/components/shared/DetailsField';
import type { LoraFolderMetadata } from '@/lib/app/loraFolder';

type LoraPreviewProps = {
  metadata: LoraFolderMetadata;
};

// A folder described only by its PEFT config carries no identity of its own (the user supplies
// that in the form), so the identity card and adapter ID only appear for manifest folders. The
// card already shows the rank, so the rank field is only needed when the card is absent.
export function LoraPreview({ metadata }: LoraPreviewProps) {
  const { t } = useTranslation('loras');
  const manifest = metadata.source === 'manifest' ? metadata : null;
  const { hyperparameters } = metadata;
  return (
    <div
      className="flex flex-col gap-4 text-sm"
      data-testid="onboard-lora-preview"
    >
      {manifest ? (
        <Card variant="secondary" data-testid="onboard-lora-preview-card">
          <CardBody className="flex min-w-0 flex-col gap-1">
            <span className="text-foreground">
              {manifest.displayName ?? <NoDataDisplay />}
            </span>
            {manifest.description ? (
              <span className="whitespace-pre-wrap wrap-break-word text-xs text-muted">
                {manifest.description}
              </span>
            ) : null}
            <LoraMetadataLine
              compatibleWith={manifest.compatibleWith}
              rank={manifest.rank}
            />
          </CardBody>
        </Card>
      ) : null}
      <div className="flex flex-col gap-4">
        {manifest && (
          <DetailsField label={t('onboard.fields.adapterId')}>
            <span className="font-mono">{manifest.modelId}</span>
          </DetailsField>
        )}
        <div
          className={cn('grid gap-4', manifest ? 'grid-cols-2' : 'grid-cols-3')}
        >
          {!manifest && (
            <DetailsField label={t('onboard.fields.rank')}>
              {hyperparameters.rank ?? <NoDataDisplay />}
            </DetailsField>
          )}
          <DetailsField label={t('onboard.fields.alpha')}>
            {hyperparameters.alpha ?? <NoDataDisplay />}
          </DetailsField>
          <DetailsField label={t('onboard.fields.dropout')}>
            {hyperparameters.dropout ?? <NoDataDisplay />}
          </DetailsField>
        </div>
      </div>
    </div>
  );
}
