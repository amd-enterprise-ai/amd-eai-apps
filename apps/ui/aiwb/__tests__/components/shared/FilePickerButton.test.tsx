// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';
import { vi } from 'vitest';

import { FilePickerButton } from '@/components/shared/FilePickerButton';
import wrapper from '@/__tests__/ProviderWrapper';

const renderPicker = (
  props: Partial<React.ComponentProps<typeof FilePickerButton>> = {},
) => {
  const onSelect = vi.fn();
  const onClear = vi.fn();
  render(
    <FilePickerButton
      chooseLabel="Choose file"
      clearLabel="Remove file"
      inputLabel="Profile file"
      inputTestId="picker-input"
      fileNameTestId="picker-name"
      onSelect={onSelect}
      onClear={onClear}
      {...props}
    />,
    { wrapper },
  );
  return { onSelect, onClear };
};

describe('FilePickerButton', () => {
  it('offers only the choose button before a file is picked', () => {
    renderPicker();
    expect(screen.getByText('Choose file')).toBeInTheDocument();
    expect(screen.queryByTestId('picker-name')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Remove file')).not.toBeInTheDocument();
  });

  it('opens the file dialog from the choose button', () => {
    renderPicker();
    const input = screen.getByTestId('picker-input') as HTMLInputElement;
    const click = vi.spyOn(input, 'click');
    fireEvent.click(screen.getByText('Choose file'));
    expect(click).toHaveBeenCalled();
  });

  // jsdom already reports value "" for a file input, so the reset is only observable as a write.
  const trackValueWrites = (input: HTMLInputElement) => {
    const writes: string[] = [];
    Object.defineProperty(input, 'value', {
      configurable: true,
      get: () => '',
      set: (next: string) => {
        writes.push(next);
      },
    });
    return writes;
  };

  it('reports the chosen file and resets the input so it can be picked again', () => {
    const { onSelect } = renderPicker();
    const input = screen.getByTestId('picker-input') as HTMLInputElement;
    const writes = trackValueWrites(input);
    const file = new File(['a: 1'], 'profile.yaml', { type: 'text/yaml' });
    fireEvent.change(input, { target: { files: [file] } });
    expect(onSelect).toHaveBeenCalledWith(file);
    expect(writes).toEqual(['']);
  });

  it('resets the input when the file is cleared so the same file can be picked again', () => {
    renderPicker({ fileName: 'profile.yaml' });
    const writes = trackValueWrites(
      screen.getByTestId('picker-input') as HTMLInputElement,
    );
    fireEvent.click(screen.getByLabelText('Remove file'));
    expect(writes).toEqual(['']);
  });

  it('ignores a dialog that was closed without a file', () => {
    const { onSelect } = renderPicker();
    fireEvent.change(screen.getByTestId('picker-input'), {
      target: { files: [] },
    });
    expect(onSelect).not.toHaveBeenCalled();
  });

  it('shows the file name with a clear button that forgets it', () => {
    const { onClear } = renderPicker({ fileName: 'profile.yaml' });
    expect(screen.getByTestId('picker-name')).toHaveTextContent('profile.yaml');
    fireEvent.click(screen.getByLabelText('Remove file'));
    expect(onClear).toHaveBeenCalled();
  });

  it('disables the input and both buttons when disabled', () => {
    renderPicker({ fileName: 'profile.yaml', isDisabled: true });
    expect(screen.getByTestId('picker-input')).toBeDisabled();
    expect(screen.getByText('Choose file').closest('button')).toBeDisabled();
    expect(screen.getByLabelText('Remove file')).toBeDisabled();
  });
});
