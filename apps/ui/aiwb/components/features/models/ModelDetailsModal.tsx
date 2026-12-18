// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { Chip, Modal } from '@amdenterpriseai/components';

import { useTranslation } from 'next-i18next';

import {
  AIM_MODEL_NAME_LABEL,
  AIM_MODEL_SOURCE_DESCRIPTION_ANNOTATION,
} from '@/types/aims';
import type { components } from '@/types/api';

import AIMConditionsList from '@/components/shared/AIMConditionsList';
import { DetailsField } from '@/components/shared/DetailsField';
import { TrainingProvenanceFields } from '@/components/shared/TrainingProvenanceFields';
import {
  parseFineTuningProvenance,
  resolveBaseModelSource,
} from '@/lib/app/aims';

interface Props {
  model: components['schemas']['AIMModelResource'] | undefined;
  onOpenChange: (isOpen: boolean) => void;
  isOpen: boolean;
}

const ModelDetailsModal = ({ model, isOpen, onOpenChange }: Props) => {
  const { t } = useTranslation('models', { keyPrefix: 'customModels' });

  const handleClose = () => onOpenChange(false);

  const name =
    model?.metadata.labels?.[AIM_MODEL_NAME_LABEL] || model?.metadata.name;
  const canonicalName = model
    ? resolveBaseModelSource(model)?.modelId
    : undefined;
  const description =
    model?.metadata.annotations?.[AIM_MODEL_SOURCE_DESCRIPTION_ANNOTATION];
  const { hyperparameters, datasets } = parseFineTuningProvenance(
    model?.metadata.annotations,
  );
  const conditions = model?.status?.conditions ?? [];
  const provenanceLabels = {
    hyperparameters: t('list.actions.details.modal.fields.hyperparameters'),
    epochs: t('list.actions.details.modal.fields.epochs'),
    learningRate: t('list.actions.details.modal.fields.learningRate'),
    batchSize: t('list.actions.details.modal.fields.batchSize'),
    loraRank: t('list.actions.details.modal.fields.loraRank'),
    loraAlpha: t('list.actions.details.modal.fields.loraAlpha'),
    loraDropout: t('list.actions.details.modal.fields.loraDropout'),
    datasets: t('list.actions.details.modal.fields.datasets'),
  };

  return (
    <>
      {isOpen && (
        <Modal
          onClose={handleClose}
          title={
            t('list.actions.details.modal.title', {
              modelName: name ?? 'Model',
            }) as string
          }
          size="lg"
        >
          {model ? (
            <div className="space-y-4" data-testid="model-details-modal">
              <div className="grid grid-cols-2 gap-4 text-sm">
                <DetailsField
                  label={t('list.actions.details.modal.fields.name')}
                >
                  <p>{name}</p>
                </DetailsField>
                {canonicalName && (
                  <DetailsField
                    label={t('list.actions.details.modal.fields.baseModel')}
                  >
                    <p className="font-mono">{canonicalName}</p>
                  </DetailsField>
                )}
                {description && (
                  <DetailsField
                    label={t('list.actions.details.modal.fields.description')}
                    className="col-span-2"
                  >
                    <p className="whitespace-pre-wrap wrap-break-word">
                      {description}
                    </p>
                  </DetailsField>
                )}
                <DetailsField
                  label={t('list.actions.details.modal.fields.resourceName')}
                >
                  <p className="font-mono text-xs">{model.metadata.name}</p>
                </DetailsField>
                {model.status?.status && (
                  <DetailsField
                    label={t('list.actions.details.modal.fields.status')}
                  >
                    <Chip
                      size="sm"
                      color={
                        model.status.status === 'Ready'
                          ? 'success'
                          : model.status.status === 'Degraded' ||
                              model.status.status === 'Failed'
                            ? 'danger'
                            : 'warning'
                      }
                      variant="flat"
                    >
                      {model.status.status}
                    </Chip>
                  </DetailsField>
                )}
                <TrainingProvenanceFields
                  hyperparameters={hyperparameters}
                  datasets={datasets}
                  labels={provenanceLabels}
                />
              </div>

              {conditions.length > 0 && (
                <DetailsField
                  label={t('list.actions.details.modal.fields.conditions')}
                >
                  <div className="mt-2">
                    <AIMConditionsList conditions={conditions} />
                  </div>
                </DetailsField>
              )}
            </div>
          ) : (
            <div className="p-4 text-foreground">
              {t('list.actions.details.modal.modelNotFound')}
            </div>
          )}
        </Modal>
      )}
    </>
  );
};

export default ModelDetailsModal;
