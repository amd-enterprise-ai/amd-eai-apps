// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  ActionButton,
  FormRadioGroup,
  Radio,
  Select,
  SelectItem,
  SortableColumnHeader,
  Table,
  Tooltip,
  cn,
  type Selection,
  type SortDescriptor,
} from '@amdenterpriseai/components';
import { IconAlertTriangle, IconDownload } from '@tabler/icons-react';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'next-i18next';
import type { UseFormReturn } from 'react-hook-form';

import { FilePickerButton } from '@/components/shared/FilePickerButton';
import { useDownloadProfile } from '@/hooks/useDownloadProfile';
import { getMetricTranslationKey } from '@/lib/app/aims';
import { translationKeyGenerator } from '@/lib/app/i18n';
import { getInferenceProfileYaml } from '@/lib/app/inference';
import {
  ADVANCED_PARAM_AUTOMATIC,
  ADVANCED_PROFILE_CUSTOM,
  formatAccelerator,
  formatClass,
} from '@/lib/app/aims/filterProfilesByAdvancedParams';
import {
  AIM_PROFILE_TYPE_OPTIMIZED,
  type AIMClusterProfile,
} from '@/types/aims';

import type { AdvancedProfileOptions, DeployAIMFormValues } from './types';
import { UnoptimizedProfileBadge } from './UnoptimizedProfileBadge';

type AdvancedProfileFieldsProps = {
  form: UseFormReturn<DeployAIMFormValues>;
  advancedProfileOptions: AdvancedProfileOptions;
  filteredProfiles: AIMClusterProfile[];
  noProfileMatches: boolean;
};

// The backend refuses a profile YAML larger than this, so a bigger file is rejected before it is read.
const MAX_PROFILE_YAML_BYTES = 64 * 1024;

type ProfileYamlError =
  | 'customProfileEmpty'
  | 'customProfileTooLarge'
  | 'customProfileUnreadable';

const PROFILE_YAML_ERROR_KEYS = {
  customProfileEmpty:
    'deployAIM.fields.advancedProfileParams.customProfileEmpty',
  customProfileTooLarge:
    'deployAIM.fields.advancedProfileParams.customProfileTooLarge',
  customProfileUnreadable:
    'deployAIM.fields.advancedProfileParams.customProfileUnreadable',
} as const satisfies Record<ProfileYamlError, string>;

const getProfileYamlErrorTranslationKey = translationKeyGenerator(
  PROFILE_YAML_ERROR_KEYS,
  'customProfileUnreadable',
);

type ProfileYamlReadResult = { text: string } | { error: ProfileYamlError };

type ProfileSortColumn = 'accelerator' | 'precision' | 'metric' | 'class';
type AdvancedParamName =
  | 'optimizationClass'
  | 'gpuModel'
  | 'precision'
  | 'gpuCount';

const readProfileYaml = async (file: File): Promise<ProfileYamlReadResult> => {
  if (file.size === 0) return { error: 'customProfileEmpty' };
  if (file.size > MAX_PROFILE_YAML_BYTES) {
    return { error: 'customProfileTooLarge' };
  }
  try {
    const text = await file.text();
    return text.trim() === '' ? { error: 'customProfileEmpty' } : { text };
  } catch {
    // A file removed or locked after it was picked rejects the read; the user can pick it again.
    return { error: 'customProfileUnreadable' };
  }
};

const selectionToString = (keys: Selection): string =>
  String(Array.from(keys)[0] ?? ADVANCED_PARAM_AUTOMATIC);

const profileSortKey = (
  profile: AIMClusterProfile,
  column: ProfileSortColumn,
  translateMetric: (metric: string) => string,
): string => {
  const spec = profile.spec;
  switch (column) {
    case 'accelerator':
      return `${spec?.acceleratorModel ?? ''}\0${spec?.acceleratorCount ?? 0}`;
    case 'precision':
      return spec?.precision ?? '';
    case 'metric':
      return spec?.metric ? translateMetric(String(spec.metric)) : '';
    case 'class':
      return spec?.type ?? '';
  }
};

export function AdvancedProfileFields({
  form,
  advancedProfileOptions,
  filteredProfiles,
  noProfileMatches,
}: AdvancedProfileFieldsProps) {
  const { t } = useTranslation('models');
  const downloadProfile = useDownloadProfile();
  const [sortDescriptor, setSortDescriptor] = useState<SortDescriptor>({
    column: 'accelerator',
    direction: 'ascending',
  });

  const profileAutomaticLabel = t(
    'deployAIM.fields.advancedProfileParams.automaticSelection',
  );
  const profileAutomaticPlaceholder = t(
    'deployAIM.fields.advancedProfileParams.automaticSelectionFromProfiles',
    { count: filteredProfiles.length },
  );

  const profileSelectPlaceholder = noProfileMatches
    ? t('deployAIM.fields.advancedProfileParams.noMatchingProfiles')
    : profileAutomaticPlaceholder;

  const translateMetric = (metric: string) =>
    t(getMetricTranslationKey(metric));

  const column = sortDescriptor.column as ProfileSortColumn;
  const direction = sortDescriptor.direction === 'descending' ? -1 : 1;
  const sortedProfiles = [...filteredProfiles].sort(
    (a, b) =>
      direction *
      profileSortKey(a, column, translateMetric).localeCompare(
        profileSortKey(b, column, translateMetric),
        undefined,
        { numeric: true },
      ),
  );

  const setAdvancedParam = (name: AdvancedParamName, keys: Selection) => {
    form.setValue(name, selectionToString(keys), { shouldDirty: true });
  };

  const profileTableLabel = t('deployAIM.fields.advancedProfileParams.profile');
  const downloadLabel = t('deployAIM.fields.advancedProfileParams.download');
  const advancedParams: Array<{
    name: AdvancedParamName;
    label: string;
    options: string[];
    capitalize?: boolean;
  }> = [
    {
      name: 'gpuModel',
      label: t('deployAIM.fields.advancedProfileParams.gpu'),
      options: advancedProfileOptions.gpuModels,
    },
    {
      name: 'gpuCount',
      label: t('deployAIM.fields.advancedProfileParams.gpuCount'),
      options: advancedProfileOptions.gpuCounts,
    },
    {
      name: 'precision',
      label: t('deployAIM.fields.advancedProfileParams.precision'),
      options: advancedProfileOptions.precisions,
    },
    {
      name: 'optimizationClass',
      label: t('deployAIM.fields.advancedProfileParams.optimizationClass'),
      options: advancedProfileOptions.optimizationClasses,
      capitalize: true,
    },
  ];
  const columns: Array<{
    id: ProfileSortColumn;
    label: string;
    isRowHeader?: boolean;
  }> = [
    {
      id: 'accelerator',
      label: t('deployAIM.fields.advancedProfileParams.gpu'),
      isRowHeader: true,
    },
    {
      id: 'precision',
      label: t('deployAIM.fields.advancedProfileParams.precision'),
    },
    {
      id: 'metric',
      label: t('deployAIM.fields.advancedProfileParams.metric'),
    },
    {
      id: 'class',
      label: t('deployAIM.fields.advancedProfileParams.class'),
    },
  ];

  const [profileName, profileYamlFileName] = form.watch([
    'profileName',
    'profileYamlFileName',
  ]);
  const isCustomSelected = profileName === ADVANCED_PROFILE_CUSTOM;
  const [profileYamlError, setProfileYamlError] = useState<
    ProfileYamlError | undefined
  >();
  // The alert belongs to the file picked on the custom row; leaving the row discards it, so it
  // cannot reappear later beside a file that is no longer there. It also covers a read that
  // finishes after the user has already left the row.
  useEffect(() => {
    if (!isCustomSelected && profileYamlError) setProfileYamlError(undefined);
  }, [isCustomSelected, profileYamlError]);
  // Only the latest selection may update the form: a slower earlier read, or one finishing after
  // unmount, would otherwise restore a file the user no longer means.
  const selectionGeneration = useRef(0);
  useEffect(
    () => () => {
      selectionGeneration.current += 1;
    },
    [],
  );
  const setProfileYaml = async (file: File | undefined) => {
    selectionGeneration.current += 1;
    const generation = selectionGeneration.current;
    // The previous file must not stay deployable while its replacement is being read.
    form.setValue('profileYaml', undefined, { shouldDirty: true });
    form.setValue('profileYamlFileName', undefined, { shouldDirty: true });
    const result = file ? await readProfileYaml(file) : undefined;
    if (generation !== selectionGeneration.current) return;
    const accepted = result && 'text' in result;
    setProfileYamlError(result && 'error' in result ? result.error : undefined);
    form.setValue('profileYaml', accepted ? result.text : undefined, {
      shouldDirty: true,
    });
    form.setValue('profileYamlFileName', accepted ? file?.name : undefined, {
      shouldDirty: true,
    });
  };
  const customProfileLabel = t(
    'deployAIM.fields.advancedProfileParams.customProfile',
  );
  const selectProfile = (profileName: string) => {
    form.setValue('profileName', profileName, {
      shouldDirty: true,
      shouldValidate: true,
    });
  };

  return (
    <div className="flex flex-col gap-4 pl-1">
      <div className="grid grid-cols-4 gap-4">
        {advancedParams.map(({ name, label, options, capitalize }) => (
          <Select
            key={name}
            name={name}
            defaultSelectedKeys={[
              form.getValues(name) ?? ADVANCED_PARAM_AUTOMATIC,
            ]}
            onSelectionChange={(keys) => setAdvancedParam(name, keys)}
            label={label}
            aria-label={label}
            placeholder={t(
              'deployAIM.fields.advancedProfileParams.placeholder',
            )}
            className={cn(
              '[&_[data-slot=select-trigger]]:w-full [&_[data-slot=select-trigger]]:min-w-0',
              capitalize && '[&_[data-slot=select-value]]:capitalize',
            )}
          >
            <SelectItem key={ADVANCED_PARAM_AUTOMATIC}>
              {t('deployAIM.fields.advancedProfileParams.automatic')}
            </SelectItem>
            {options.map((value) => (
              <SelectItem
                key={value}
                className={capitalize ? 'capitalize' : undefined}
              >
                {value}
              </SelectItem>
            ))}
          </Select>
        ))}
      </div>
      <div className="flex flex-col gap-2">
        <FormRadioGroup
          name="profileName"
          form={form}
          aria-label={profileTableLabel}
          className="[&_[data-slot=radio]]:mt-0"
        >
          <Table.Root>
            <Table.ScrollContainer>
              <Table.Content
                aria-label={profileTableLabel}
                sortDescriptor={sortDescriptor}
                onSortChange={setSortDescriptor}
                onRowAction={(rowId) => selectProfile(String(rowId))}
                selectionMode="none"
                className="w-full"
                data-testid="deployAimAdvancedProfileTable"
              >
                <Table.Header>
                  <Table.Column id="select" className="w-10 pr-0">
                    <span className="sr-only">
                      {t('deployAIM.fields.advancedProfileParams.select')}
                    </span>
                  </Table.Column>
                  {columns.map(({ id, label, isRowHeader }) => (
                    <Table.Column
                      key={id}
                      id={id}
                      allowsSorting
                      isRowHeader={isRowHeader}
                    >
                      {({
                        sortDirection,
                      }: {
                        sortDirection?: 'ascending' | 'descending';
                      }) => (
                        <SortableColumnHeader sortDirection={sortDirection}>
                          {label}
                        </SortableColumnHeader>
                      )}
                    </Table.Column>
                  ))}
                  <Table.Column id="download" className="w-10 pl-0">
                    <span className="sr-only">{downloadLabel}</span>
                  </Table.Column>
                </Table.Header>
                <Table.Body>
                  <Table.Row
                    id={ADVANCED_PARAM_AUTOMATIC}
                    className="cursor-pointer"
                  >
                    <Table.Cell className="pr-0">
                      <Radio
                        value={ADVANCED_PARAM_AUTOMATIC}
                        aria-label={profileAutomaticLabel}
                      />
                    </Table.Cell>
                    <Table.Cell colSpan={5}>
                      <span className="inline-flex items-center gap-2 text-sm">
                        {noProfileMatches ? (
                          <IconAlertTriangle
                            size={18}
                            className="shrink-0 text-warning"
                            aria-hidden
                          />
                        ) : null}
                        <span className="font-medium">
                          {profileAutomaticLabel}
                        </span>
                        <span className="text-muted">
                          {profileSelectPlaceholder}
                        </span>
                      </span>
                    </Table.Cell>
                  </Table.Row>
                  <Table.Row
                    id={ADVANCED_PROFILE_CUSTOM}
                    className="cursor-pointer"
                  >
                    <Table.Cell className="pr-0">
                      <Radio
                        value={ADVANCED_PROFILE_CUSTOM}
                        aria-label={customProfileLabel}
                      />
                    </Table.Cell>
                    <Table.Cell colSpan={5}>
                      {/* Fixed to one text line: the buttons are taller and centered on it, so selecting the row never makes it taller than the others. */}
                      <div className="flex h-5 items-center justify-between gap-4 text-sm">
                        <span className="inline-flex items-center gap-2">
                          <span className="font-medium">
                            {customProfileLabel}
                          </span>
                          <span className="text-muted">
                            {t(
                              'deployAIM.fields.advancedProfileParams.customProfileDescription',
                            )}
                          </span>
                        </span>
                        {isCustomSelected ? (
                          <FilePickerButton
                            accept=".yaml,.yml"
                            fileName={profileYamlFileName}
                            chooseLabel={t(
                              'deployAIM.fields.advancedProfileParams.customProfileChoose',
                            )}
                            clearLabel={t(
                              'deployAIM.fields.advancedProfileParams.customProfileClear',
                            )}
                            inputLabel={customProfileLabel}
                            inputTestId="deployAimProfileYaml"
                            fileNameTestId="deployAimProfileYamlFileName"
                            onSelect={(file) => {
                              selectProfile(ADVANCED_PROFILE_CUSTOM);
                              void setProfileYaml(file);
                            }}
                            onClear={() => setProfileYaml(undefined)}
                          />
                        ) : null}
                      </div>
                    </Table.Cell>
                  </Table.Row>
                  {sortedProfiles.map((profile) => {
                    const spec = profile.spec;
                    const isOptimized =
                      spec?.type === AIM_PROFILE_TYPE_OPTIMIZED;
                    const accelerator = formatAccelerator(profile);
                    const precision = spec?.precision ?? '—';
                    const metric = spec?.metric
                      ? translateMetric(String(spec.metric))
                      : '—';
                    const profileClass = formatClass(spec?.type ?? undefined);
                    const rowLabel = `${accelerator}, ${precision}, ${metric}, ${profileClass}`;
                    return (
                      <Table.Row
                        key={profile.metadata.name}
                        id={profile.metadata.name}
                        className="cursor-pointer"
                      >
                        <Table.Cell className="pr-0">
                          <Radio
                            value={profile.metadata.name}
                            aria-label={rowLabel}
                          />
                        </Table.Cell>
                        <Table.Cell>{accelerator}</Table.Cell>
                        <Table.Cell>{precision}</Table.Cell>
                        <Table.Cell className="capitalize">{metric}</Table.Cell>
                        <Table.Cell>
                          <span className="inline-flex items-center gap-2 capitalize">
                            {profileClass}
                            {!isOptimized ? <UnoptimizedProfileBadge /> : null}
                          </span>
                        </Table.Cell>
                        <Table.Cell className="pl-0">
                          {/* Pressing the button must not also select the row. */}
                          <Tooltip content={downloadLabel}>
                            <ActionButton
                              tertiary
                              size="sm"
                              type="button"
                              aria-label={downloadLabel}
                              data-testid={`deployAimProfileDownload-${profile.metadata.name}`}
                              icon={<IconDownload size={16} />}
                              onPress={() =>
                                void downloadProfile(() =>
                                  getInferenceProfileYaml(
                                    profile.metadata.name,
                                  ),
                                )
                              }
                            />
                          </Tooltip>
                        </Table.Cell>
                      </Table.Row>
                    );
                  })}
                </Table.Body>
              </Table.Content>
            </Table.ScrollContainer>
          </Table.Root>
        </FormRadioGroup>
        {isCustomSelected && profileYamlError ? (
          <p
            role="alert"
            className="text-sm text-danger"
            data-testid="deployAimProfileYamlError"
          >
            {t(getProfileYamlErrorTranslationKey(profileYamlError))}
          </p>
        ) : null}
      </div>
    </div>
  );
}
