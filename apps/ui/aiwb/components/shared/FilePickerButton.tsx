// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { ActionButton } from '@amdenterpriseai/components';
import { IconX } from '@tabler/icons-react';
import { type ChangeEvent, useRef } from 'react';

type FilePickerButtonProps = {
  accept?: string;
  fileName?: string;
  chooseLabel: string;
  clearLabel: string;
  inputLabel: string;
  inputTestId?: string;
  fileNameTestId?: string;
  isDisabled?: boolean;
  onSelect: (file: File) => void;
  onClear: () => void;
};

/**
 * A compact single-file picker that fits inside a table row or a toolbar: a button that opens the
 * system file dialog, the chosen file name, and a button to forget it. Every part is small enough
 * not to make its row taller. Use `FormFileUpload` from the shared components for a form field with
 * a drop zone.
 */
export function FilePickerButton({
  accept,
  fileName,
  chooseLabel,
  clearLabel,
  inputLabel,
  inputTestId,
  fileNameTestId,
  isDisabled = false,
  onSelect,
  onClear,
}: FilePickerButtonProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const resetInput = () => {
    if (inputRef.current) inputRef.current.value = '';
  };
  const handleChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (file) onSelect(file);
    // A cleared value lets the same file be picked again after it was removed.
    resetInput();
  };
  const handleClear = () => {
    resetInput();
    onClear();
  };
  return (
    <span className="inline-flex items-center gap-2">
      <input
        ref={inputRef}
        type="file"
        accept={accept}
        className="hidden"
        aria-label={inputLabel}
        data-testid={inputTestId}
        disabled={isDisabled}
        onChange={handleChange}
      />
      {fileName ? (
        <span
          className="max-w-64 truncate"
          title={fileName}
          data-testid={fileNameTestId}
        >
          {fileName}
        </span>
      ) : null}
      <ActionButton
        secondary
        size="sm"
        type="button"
        isDisabled={isDisabled}
        onPress={() => inputRef.current?.click()}
      >
        {chooseLabel}
      </ActionButton>
      {fileName ? (
        <ActionButton
          tertiary
          size="sm"
          type="button"
          icon={<IconX size={16} />}
          aria-label={clearLabel}
          isDisabled={isDisabled}
          onPress={handleClear}
        />
      ) : null}
    </span>
  );
}
