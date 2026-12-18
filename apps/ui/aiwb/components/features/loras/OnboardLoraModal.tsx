// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  ActionButton,
  Alert,
  FormInput,
  FormSelect,
  FormTextarea,
  ManagedForm,
  Modal,
  SelectItem,
  Spinner,
} from '@amdenterpriseai/components';
import { displayBytesInOptimalUnit } from '@amdenterpriseai/utils/app';
import { useTranslation } from 'next-i18next';
import { useMemo, useRef, useState } from 'react';
import type { UseFormReturn } from 'react-hook-form';
import { z } from 'zod';

import { LoraFolderPicker } from '@/components/features/loras/LoraFolderPicker';
import { LoraPreview } from '@/components/features/loras/LoraPreview';
import { useAdapterCapableBaseModels } from '@/hooks/useAdapterCapableBaseModels';
import {
  analyzeLoraFolder,
  LORA_MODEL_ID_PATTERN,
  NO_TRAINING_SETTINGS,
  type LoraFolderAnalysis,
  type LoraFolderFile,
  type LoraFolderIssue,
  type LoraFolderPeftMetadata,
  type LoraHyperparameterPreview,
  type LoraTrainingSettings,
} from '@/lib/app/loraFolder';
import type { components } from '@/types/api';
import type { FinetunableModel } from '@/types/models';

type CreateArtifactRequest = components['schemas']['CreateArtifactRequest'];

export type OnboardLoraSubmission = {
  files: LoraFolderFile[];
  folderName: string;
  totalSizeBytes: number;
  createRequest: CreateArtifactRequest;
};

type Props = {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (submission: OnboardLoraSubmission) => void;
};

// The translated validation messages need `t`, so they are layered on in the component; the
// value shape is fixed here so the form type cannot drift from the schema.
const peftFormBaseSchema = z.object({
  modelId: z.string().trim(),
  displayName: z.string().trim(),
  description: z.string().trim(),
  compatibleModel: z.string().trim(),
});

type PeftFormValues = z.infer<typeof peftFormBaseSchema>;

// PEFT-only folders carry no training settings, so they are sent as null; an exported adapter's
// manifest supplies the ones it recorded.
function toHyperparameters(
  preview: LoraHyperparameterPreview,
  training: LoraTrainingSettings = NO_TRAINING_SETTINGS,
): CreateArtifactRequest['hyperparameters'] {
  return {
    ...training,
    lora: {
      rank: preview.rank,
      alpha: preview.alpha,
      dropout: preview.dropout,
    },
  };
}

function IssueMessage({ issue }: { issue: LoraFolderIssue }) {
  const { t } = useTranslation('loras');
  switch (issue.type) {
    case 'missingFiles':
      return t('onboard.issues.missingFiles', {
        files: issue.files.join(', '),
      });
    case 'tooManyFiles':
      return t('onboard.issues.tooManyFiles', {
        count: issue.count,
        max: issue.max,
      });
    case 'invalidPath':
      return t('onboard.issues.invalidPath', { path: issue.path });
    case 'pathTooLong':
      return t('onboard.issues.pathTooLong', {
        path: issue.path,
        max: issue.maxBytes,
      });
    case 'fileTooLarge':
      return t('onboard.issues.fileTooLarge', {
        path: issue.path,
        max: displayBytesInOptimalUnit(issue.maxBytes),
      });
    case 'peftConfigInvalid':
      return t('onboard.issues.peftConfigInvalid', {
        message: issue.message,
      });
    case 'manifestInvalid':
      return t('onboard.issues.manifestInvalid', { message: issue.message });
    case 'manifestRankMismatch':
      return t('onboard.issues.manifestRankMismatch', {
        manifestRank: issue.manifestRank,
        peftRank: issue.peftRank,
      });
  }
}

function PeftFields({
  form,
  metadata,
  models,
  hasCatalogError,
}: {
  form: UseFormReturn<PeftFormValues>;
  metadata: LoraFolderPeftMetadata;
  models: FinetunableModel[];
  hasCatalogError: boolean;
}) {
  const { t } = useTranslation('loras');
  return (
    <div className="flex flex-col gap-4" data-testid="onboard-lora-peft-fields">
      <LoraPreview metadata={metadata} />
      <FormInput<PeftFormValues>
        form={form}
        name="modelId"
        label={t('onboard.fields.adapterId')}
        placeholder={t('onboard.peft.adapterId.placeholder')}
        isRequired
      />
      <FormInput<PeftFormValues>
        form={form}
        name="displayName"
        label={t('onboard.fields.displayName')}
      />
      <FormTextarea<PeftFormValues>
        form={form}
        name="description"
        label={t('onboard.fields.description')}
      />
      {hasCatalogError ? (
        <Alert
          data-testid="onboard-lora-catalog-error"
          status="danger"
          title={t('onboard.peft.catalogError.title')}
          description={t('onboard.peft.catalogError.description')}
        />
      ) : models.length === 0 ? (
        <Alert
          data-testid="onboard-lora-no-compatible-models"
          status="warning"
          title={t('onboard.peft.noCompatibleModels.title')}
          description={t('onboard.peft.noCompatibleModels.description')}
        />
      ) : (
        <FormSelect<PeftFormValues>
          form={form}
          name="compatibleModel"
          label={t('onboard.fields.compatibleModel')}
          placeholder={t('onboard.peft.compatibleModel.placeholder')}
          isRequired
        >
          {models.map((model) => (
            <SelectItem key={model.canonicalName}>
              {model.canonicalName}
            </SelectItem>
          ))}
        </FormSelect>
      )}
    </div>
  );
}

/**
 * Mounts the modal body only while open so closing discards the selected folder and its
 * analysis; the page closes the modal itself after a submit, bypassing the modal's own handlers.
 */
export function OnboardLoraModal({ isOpen, onClose, onSubmit }: Props) {
  return isOpen ? (
    <OnboardLoraModalContent onClose={onClose} onSubmit={onSubmit} />
  ) : null;
}

function OnboardLoraModalContent({ onClose, onSubmit }: Omit<Props, 'isOpen'>) {
  const { t } = useTranslation('loras');
  const { t: tCommon } = useTranslation('common');
  const formRef = useRef<HTMLFormElement>(null);
  const [analysis, setAnalysis] = useState<LoraFolderAnalysis | null>(null);
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const {
    models,
    isLoading: isLoadingModels,
    error: modelsError,
  } = useAdapterCapableBaseModels();

  const handleFolderSelected = async (files: File[]) => {
    setAnalysis(null);
    setIsAnalyzing(true);
    try {
      setAnalysis(await analyzeLoraFolder(files));
    } finally {
      setIsAnalyzing(false);
    }
  };

  const isManifestPath =
    analysis?.valid && analysis.metadata.source === 'manifest';
  // The peft path's compatible-model select needs the catalog loaded before it can prefill a
  // match, so the form (and its default values) only mount once that settles.
  const isReadyToConfigure =
    analysis?.valid && (isManifestPath || !isLoadingModels);
  // Without a base model to pick, the peft form renders no select, so submitting would fail
  // validation on a field the user cannot see.
  const hasNoSelectableBaseModel =
    !isManifestPath && (Boolean(modelsError) || models.length === 0);

  const peftFormSchema = useMemo(
    () =>
      peftFormBaseSchema.superRefine((values, ctx) => {
        if (!values.modelId) {
          ctx.addIssue({
            code: z.ZodIssueCode.custom,
            message: t('onboard.peft.validation.adapterIdRequired'),
            path: ['modelId'],
          });
        } else if (!LORA_MODEL_ID_PATTERN.test(values.modelId)) {
          ctx.addIssue({
            code: z.ZodIssueCode.custom,
            message: t('onboard.peft.validation.adapterIdFormat'),
            path: ['modelId'],
          });
        }
        if (!values.compatibleModel) {
          ctx.addIssue({
            code: z.ZodIssueCode.custom,
            message: t('onboard.peft.validation.compatibleModelRequired'),
            path: ['compatibleModel'],
          });
        }
      }),
    [t],
  );

  const peftDefaultValues = useMemo((): PeftFormValues | undefined => {
    if (!analysis?.valid || analysis.metadata.source !== 'peft') {
      return undefined;
    }
    const { metadata } = analysis;
    const matched = models.find(
      (model) => model.canonicalName === metadata.baseModelNameOrPath,
    );
    return {
      modelId: '',
      displayName: metadata.folderName,
      description: '',
      compatibleModel: matched?.canonicalName ?? '',
    };
  }, [analysis, models]);

  const handleManifestSubmit = () => {
    if (!analysis?.valid || analysis.metadata.source !== 'manifest') return;
    const { metadata } = analysis;
    onSubmit({
      files: metadata.files,
      folderName: metadata.folderName,
      totalSizeBytes: metadata.totalSizeBytes,
      createRequest: {
        type: 'adapter',
        source: { type: 'upload' },
        modelId: metadata.modelId,
        compatibleWith: metadata.compatibleWith,
        rank: metadata.rank,
        displayName: metadata.displayName,
        description: metadata.description,
        hyperparameters: toHyperparameters(
          metadata.hyperparameters,
          metadata.trainingSettings,
        ),
        files: metadata.files.map((entry) => entry.relativePath),
      },
    });
  };

  const handlePeftFormSuccess = (values: PeftFormValues) => {
    if (!analysis?.valid || analysis.metadata.source !== 'peft') return;
    const { metadata } = analysis;
    onSubmit({
      files: metadata.files,
      folderName: metadata.folderName,
      totalSizeBytes: metadata.totalSizeBytes,
      createRequest: {
        type: 'adapter',
        source: { type: 'upload' },
        modelId: values.modelId.trim(),
        compatibleWith: [values.compatibleModel],
        rank: metadata.hyperparameters.rank,
        displayName: values.displayName.trim() || null,
        description: values.description.trim() || null,
        hyperparameters: toHyperparameters(metadata.hyperparameters),
        files: metadata.files.map((entry) => entry.relativePath),
      },
    });
  };

  return (
    <Modal
      title={t('onboard.title')}
      onClose={onClose}
      isDismissible
      size="lg"
      footer={
        <>
          <ActionButton secondary onPress={onClose}>
            {tCommon('actions.cancel.title')}
          </ActionButton>
          <ActionButton
            primary
            isDisabled={
              !analysis?.valid ||
              !isReadyToConfigure ||
              hasNoSelectableBaseModel
            }
            onPress={() => {
              if (isManifestPath) {
                handleManifestSubmit();
              } else {
                formRef.current?.requestSubmit();
              }
            }}
          >
            {t('onboard.actions.onboard')}
          </ActionButton>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <p className="text-sm text-muted">{t('onboard.description')}</p>
        <LoraFolderPicker
          isDisabled={isAnalyzing}
          onFolderSelected={(files) => {
            void handleFolderSelected(files);
          }}
        />
        {isAnalyzing ? (
          <div
            className="flex min-h-32 items-center justify-center"
            data-testid="onboard-lora-analyzing"
          >
            <Spinner
              size="lg"
              color="primary"
              aria-label={t('onboard.analyzing')}
            />
          </div>
        ) : analysis && !analysis.valid ? (
          <Alert
            data-testid="onboard-lora-issues"
            status="danger"
            title={t('onboard.issues.title')}
          >
            <ul className="list-disc space-y-1 pl-5">
              {analysis.issues.map((issue, index) => (
                <li key={index}>
                  <IssueMessage issue={issue} />
                </li>
              ))}
            </ul>
          </Alert>
        ) : analysis?.valid && !isReadyToConfigure ? (
          <div
            className="flex min-h-32 items-center justify-center"
            data-testid="onboard-lora-loading-models"
          >
            <Spinner
              size="lg"
              color="primary"
              aria-label={t('onboard.loadingModels')}
            />
          </div>
        ) : analysis?.valid && analysis.metadata.source === 'manifest' ? (
          <LoraPreview metadata={analysis.metadata} />
        ) : analysis?.valid && analysis.metadata.source === 'peft' ? (
          <ManagedForm<PeftFormValues>
            formRef={formRef}
            validationSchema={peftFormSchema}
            defaultValues={peftDefaultValues}
            onFormSuccess={handlePeftFormSuccess}
            renderFields={(form) =>
              analysis.metadata.source === 'peft' ? (
                <PeftFields
                  form={form}
                  metadata={analysis.metadata}
                  models={models}
                  hasCatalogError={Boolean(modelsError)}
                />
              ) : null
            }
          />
        ) : null}
      </div>
    </Modal>
  );
}
