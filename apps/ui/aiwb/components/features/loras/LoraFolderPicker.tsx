// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { ActionButton } from '@amdenterpriseai/components';
import { displayBytesInOptimalUnit } from '@amdenterpriseai/utils/app';
import { IconFolderUp } from '@tabler/icons-react';
import { useTranslation } from 'next-i18next';
import { type ChangeEvent, useRef, useState } from 'react';

import {
  getLoraFolderName,
  readUploadableLoraFiles,
} from '@/lib/app/loraFolder';

type FolderSelection = {
  folderName: string;
  fileCount: number;
  totalSizeBytes: number;
};

type LoraFolderPickerProps = {
  isDisabled: boolean;
  onFolderSelected: (files: File[]) => void;
};

// webkitdirectory/directory have no React DOM typings; set them imperatively so
// TypeScript doesn't need an `any`-typed escape hatch on the JSX element itself.
// A callback ref (rather than a mount-only effect) is used because the input only
// exists while the modal is open.
const configureFolderInput = (input: HTMLInputElement | null) => {
  input?.setAttribute('webkitdirectory', '');
  input?.setAttribute('directory', '');
};

// Counted from the same file set the upload sends, so the summary matches what is sent.
const describeSelection = (files: File[]): FolderSelection => {
  const uploaded = readUploadableLoraFiles(files);
  return {
    folderName: getLoraFolderName(files),
    fileCount: uploaded.length,
    totalSizeBytes: uploaded.reduce((sum, entry) => sum + entry.file.size, 0),
  };
};

export function LoraFolderPicker({
  isDisabled,
  onFolderSelected,
}: LoraFolderPickerProps) {
  const { t } = useTranslation('loras');
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [selection, setSelection] = useState<FolderSelection | null>(null);
  const handleChange = (event: ChangeEvent<HTMLInputElement>) => {
    const input = event.target;
    // The FileList is live: clearing the input below would empty it, so copy it first.
    const files = Array.from(input.files ?? []);
    // Without this, choosing the same folder again fires no change event.
    input.value = '';
    if (files.length === 0) return;
    setSelection(describeSelection(files));
    onFolderSelected(files);
  };
  return (
    <div className="flex items-center justify-between gap-4 text-foreground">
      {selection ? (
        <div className="grid min-w-0 grid-cols-[auto_1fr] items-center gap-x-3 gap-y-0.5">
          <IconFolderUp
            aria-hidden
            className="row-span-2 text-muted"
            size={24}
          />
          <p className="truncate text-sm text-foreground">
            {selection.folderName}
          </p>
          <p
            className="text-xs text-muted"
            data-testid="onboard-lora-folder-summary"
          >
            {t('onboard.folder.summary', {
              count: selection.fileCount,
              size: displayBytesInOptimalUnit(selection.totalSizeBytes),
            })}
          </p>
        </div>
      ) : (
        <p className="text-sm">{t('onboard.folder.none')}</p>
      )}
      <ActionButton
        secondary
        isDisabled={isDisabled}
        onPress={() => inputRef.current?.click()}
      >
        {selection
          ? t('onboard.actions.changeFolder')
          : t('onboard.actions.chooseFolder')}
      </ActionButton>
      <input
        ref={(input) => {
          inputRef.current = input;
          configureFolderInput(input);
        }}
        type="file"
        multiple
        hidden
        data-testid="onboard-lora-folder-input"
        onChange={handleChange}
      />
    </div>
  );
}
