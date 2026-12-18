// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { Tooltip } from '@amdenterpriseai/components';
import { IconCpu, IconSquareRotatedAsterisk } from '@tabler/icons-react';
import { useTranslation } from 'next-i18next';

type LoraMetadataLineProps = {
  compatibleWith: string[];
  rank?: number | null;
};

export const LoraMetadataLine = ({
  compatibleWith,
  rank,
}: LoraMetadataLineProps) => {
  const { t } = useTranslation('loras');
  const [primaryBaseModel, ...otherBaseModels] = compatibleWith;
  if (!primaryBaseModel && rank == null) return null;
  return (
    <span className="flex min-w-0 items-center gap-1 text-xs text-muted">
      {primaryBaseModel ? (
        <span className="inline-flex min-w-0 items-center gap-1">
          <span className="inline-flex shrink-0 items-center gap-0.5">
            <IconCpu size={14} aria-hidden />
            {primaryBaseModel}
          </span>
          {otherBaseModels.length > 0 ? (
            <Tooltip
              content={
                <div className="flex flex-col gap-1">
                  {otherBaseModels.map((model) => (
                    <span key={model}>{model}</span>
                  ))}
                </div>
              }
            >
              {/* biome-ignore lint/a11y/useSemanticElements: the element reveals supplemental text rather than performing an action. */}
              <span
                className="shrink-0 cursor-help underline decoration-dotted"
                role="button"
                tabIndex={0}
              >
                {t('list.compatibleWithMoreCount', {
                  count: otherBaseModels.length,
                })}
              </span>
            </Tooltip>
          ) : null}
        </span>
      ) : null}
      {primaryBaseModel && rank != null ? <span aria-hidden>•</span> : null}
      {rank != null ? (
        <span className="inline-flex shrink-0 items-center gap-0.5">
          <IconSquareRotatedAsterisk aria-hidden size={14} />
          {rank}
        </span>
      ) : null}
    </span>
  );
};
