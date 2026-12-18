// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { LoraFolderPicker } from '@/components/features/loras/LoraFolderPicker';

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      key === 'onboard.folder.summary'
        ? `${options?.count} ${options?.count === 1 ? 'file' : 'files'} • ${options?.size}`
        : key,
  }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({
    children,
    isDisabled,
    onPress,
  }: {
    children: ReactNode;
    isDisabled?: boolean;
    onPress?: () => void;
  }) => (
    <button disabled={isDisabled} onClick={onPress} type="button">
      {children}
    </button>
  ),
}));

vi.mock('@amdenterpriseai/utils/app', () => ({
  displayBytesInOptimalUnit: (bytes: number) => `${bytes} B`,
}));

const folderFile = (relativePath: string, content: string): File => {
  const file = new File(
    [content],
    relativePath.split('/').pop() ?? relativePath,
  );
  Object.defineProperty(file, 'webkitRelativePath', {
    value: `my-lora/${relativePath}`,
    configurable: true,
  });
  return file;
};

const renderPicker = (
  props: Partial<React.ComponentProps<typeof LoraFolderPicker>> = {},
) =>
  render(
    <LoraFolderPicker
      isDisabled={false}
      onFolderSelected={vi.fn()}
      {...props}
    />,
  );

const selectFiles = (files: File[]) =>
  fireEvent.change(screen.getByTestId('onboard-lora-folder-input'), {
    target: { files },
  });

describe('LoraFolderPicker', () => {
  it('uses the primary text colour so the button does not inherit a muted one', () => {
    const { container } = renderPicker();

    expect(container.firstElementChild).toHaveClass('text-foreground');
  });

  it('prompts to choose a folder before anything is selected', () => {
    renderPicker();

    expect(screen.getByText('onboard.folder.none')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'onboard.actions.chooseFolder' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId('onboard-lora-folder-summary'),
    ).not.toBeInTheDocument();
  });

  it('shows the folder name, file count and total size once files are selected', () => {
    renderPicker();

    selectFiles([
      folderFile('adapter_config.json', '12345'),
      folderFile('adapter_model.safetensors', '1234567890'),
    ]);

    expect(screen.getByText('my-lora')).toHaveClass('text-foreground');
    expect(screen.queryByText('onboard.folder.none')).not.toBeInTheDocument();
    expect(screen.getByTestId('onboard-lora-folder-summary')).toHaveTextContent(
      '2 files • 15 B',
    );
    expect(
      screen.getByRole('button', { name: 'onboard.actions.changeFolder' }),
    ).toBeInTheDocument();
  });

  it('uses the singular form for a single file', () => {
    renderPicker();

    selectFiles([folderFile('adapter_config.json', '1234567890')]);

    expect(screen.getByTestId('onboard-lora-folder-summary')).toHaveTextContent(
      '1 file • 10 B',
    );
  });

  it('does not count files the upload skips', () => {
    renderPicker();

    selectFiles([
      folderFile('adapter_config.json', '12345'),
      folderFile('.DS_Store', 'junk-junk'),
      folderFile('.git/HEAD', 'ref'),
    ]);

    expect(screen.getByTestId('onboard-lora-folder-summary')).toHaveTextContent(
      '1 file • 5 B',
    );
  });

  it('does not count the selected manifest, which AIWB writes itself', () => {
    renderPicker();

    selectFiles([
      folderFile('adapter_config.json', '12345'),
      folderFile('adapter_model.safetensors', '1234567890'),
      folderFile('adapter-manifest.yaml', 'modelId: org/base'),
    ]);

    expect(screen.getByTestId('onboard-lora-folder-summary')).toHaveTextContent(
      '2 files • 15 B',
    );
  });

  it('reports the selected files', () => {
    const onFolderSelected = vi.fn();
    renderPicker({ onFolderSelected });

    const file = folderFile('adapter_config.json', 'x');
    selectFiles([file]);

    expect(onFolderSelected).toHaveBeenCalledTimes(1);
    expect(onFolderSelected).toHaveBeenCalledWith([file]);
  });

  it('clears the input so choosing the same folder again is detected', () => {
    const onFolderSelected = vi.fn();
    renderPicker({ onFolderSelected });
    const input = screen.getByTestId('onboard-lora-folder-input');
    const file = folderFile('adapter_config.json', 'x');
    // Browsers empty the live FileList when the input is reset, so the picker must have
    // copied the files before clearing the value.
    const liveFileList = { 0: file, length: 1 };
    const valueSetter = vi.fn(() => {
      liveFileList.length = 0;
    });
    Object.defineProperty(input, 'value', {
      configurable: true,
      get: () => '',
      set: valueSetter,
    });

    fireEvent.change(input, { target: { files: liveFileList } });

    expect(valueSetter).toHaveBeenCalledWith('');
    expect(onFolderSelected).toHaveBeenCalledWith([file]);
    expect(screen.getByTestId('onboard-lora-folder-summary')).toHaveTextContent(
      '1 file',
    );
  });

  it('ignores an empty selection', () => {
    const onFolderSelected = vi.fn();
    renderPicker({ onFolderSelected });

    selectFiles([]);

    expect(onFolderSelected).not.toHaveBeenCalled();
    expect(screen.getByText('onboard.folder.none')).toBeInTheDocument();
  });

  it('disables the button while disabled', () => {
    renderPicker({ isDisabled: true });

    expect(
      screen.getByRole('button', { name: 'onboard.actions.chooseFolder' }),
    ).toBeDisabled();
  });

  it('configures the input as a folder picker', () => {
    renderPicker();

    expect(screen.getByTestId('onboard-lora-folder-input')).toHaveAttribute(
      'webkitdirectory',
    );
  });
});
