// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { Children, isValidElement, useState } from 'react';
import type { ReactElement, ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { ZodTypeAny } from 'zod';

import { EXPORTED_MANIFEST } from '@/__tests__/testUtils/adapterManifests';
import {
  OnboardLoraModal,
  type OnboardLoraSubmission,
} from '@/components/features/loras/OnboardLoraModal';
import { useAdapterCapableBaseModels } from '@/hooks/useAdapterCapableBaseModels';
import { ADAPTER_MANIFEST_FILENAME } from '@/lib/app/loraFolder';
import type { FinetunableModel } from '@/types/models';

// jsdom's File has no text()/arrayBuffer(); the parser under test reads files through text().
if (typeof File.prototype.text !== 'function') {
  File.prototype.text = function (this: Blob) {
    return new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(reader.error);
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(this);
    });
  };
}

vi.mock('@/hooks/useAdapterCapableBaseModels', () => ({
  useAdapterCapableBaseModels: vi.fn(),
}));

// The real ManagedForm/FormInput/FormSelect stack is react-hook-form plumbing this test has no
// need to exercise; this stand-in keeps the same contract (uncontrolled-looking fields feeding a
// zod-validated submit) with plain native inputs, mirroring how AttachLoraModal.test.tsx treats
// the same library's Select.
vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({
    children,
    isDisabled,
    isLoading,
    onPress,
  }: {
    children: ReactNode;
    isDisabled?: boolean;
    isLoading?: boolean;
    onPress?: () => void;
  }) => (
    <button disabled={isDisabled || isLoading} onClick={onPress} type="button">
      {children}
    </button>
  ),
  Alert: ({
    children,
    description,
    title,
    ...props
  }: {
    children?: ReactNode;
    description?: ReactNode;
    title: ReactNode;
  }) => (
    <div role="alert" {...props}>
      {title}
      {description}
      {children}
    </div>
  ),
  Modal: ({
    children,
    footer,
    title,
  }: {
    children: ReactNode;
    footer: ReactNode;
    title: ReactNode;
  }) => (
    <div role="dialog">
      <h1>{title}</h1>
      {children}
      {footer}
    </div>
  ),
  Card: ({ children, ...props }: { children: ReactNode }) => (
    <div {...props}>{children}</div>
  ),
  CardBody: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  Tooltip: ({ children }: { children: ReactNode }) => children,
  NoDataDisplay: () => <span>not set</span>,
  cn: (...classes: (string | false | null | undefined)[]) =>
    classes.filter(Boolean).join(' '),
  Spinner: ({ 'aria-label': ariaLabel }: { 'aria-label'?: string }) => (
    <div role="status" aria-label={ariaLabel}>
      loading
    </div>
  ),
  SelectItem: ({ children }: { children: ReactNode }) => children,
  FormInput: ({
    form,
    name,
    label,
    placeholder,
    isRequired,
  }: {
    form: {
      watch: (name: string) => string;
      setValue: (name: string, value: string) => void;
    };
    name: string;
    label: string;
    placeholder?: string;
    isRequired?: boolean;
  }) => (
    <label>
      {label}
      {isRequired ? ' *' : ''}
      <input
        aria-label={label}
        placeholder={placeholder}
        value={form.watch(name) ?? ''}
        onChange={(event) => form.setValue(name, event.target.value)}
      />
    </label>
  ),
  FormTextarea: ({
    form,
    name,
    label,
  }: {
    form: {
      watch: (name: string) => string;
      setValue: (name: string, value: string) => void;
    };
    name: string;
    label: string;
  }) => (
    <label>
      {label}
      <textarea
        aria-label={label}
        value={form.watch(name) ?? ''}
        onChange={(event) => form.setValue(name, event.target.value)}
      />
    </label>
  ),
  FormSelect: ({
    form,
    name,
    label,
    placeholder,
    children,
  }: {
    form: {
      watch: (name: string) => string;
      setValue: (name: string, value: string) => void;
    };
    name: string;
    label: string;
    placeholder?: string;
    children: ReactNode;
  }) => {
    // Children.toArray rekeys every element during flattening, so the original `key` (what
    // FormSelect actually submits as the option's value) has to be read inside this callback,
    // before any such rewriting, rather than from a toArray()'d copy afterwards.
    const options: { key: string; label: ReactNode }[] = [];
    Children.forEach(children, (child) => {
      if (!isValidElement(child)) return;
      options.push({
        key: String(child.key),
        label: (child as ReactElement<{ children: ReactNode }>).props.children,
      });
    });
    return (
      <label>
        {label}
        <select
          aria-label={label}
          value={form.watch(name) ?? ''}
          onChange={(event) => form.setValue(name, event.target.value)}
        >
          <option value="">{placeholder}</option>
          {options.map((option) => (
            <option key={option.key} value={option.key}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
    );
  },
  ManagedForm: ({
    formRef,
    validationSchema,
    defaultValues,
    onFormSuccess,
    renderFields,
  }: {
    formRef: { current: HTMLFormElement | null };
    validationSchema: ZodTypeAny;
    defaultValues?: Record<string, string>;
    onFormSuccess: (values: Record<string, string>) => void;
    renderFields: (form: {
      watch: (name: string) => string;
      setValue: (name: string, value: string) => void;
    }) => ReactNode;
  }) => {
    // Mimics react-hook-form's own render-on-change-without-remount model closely enough for
    // this test: state lives here so every FormInput/FormSelect keystroke is visible immediately.
    const [values, setValues] = useState<Record<string, string>>(
      defaultValues ?? {},
    );
    const form = {
      watch: (name: string) => values[name],
      setValue: (name: string, value: string) =>
        setValues((current) => ({ ...current, [name]: value })),
    };
    const handleSubmit = (event: React.FormEvent) => {
      event.preventDefault();
      const result = validationSchema.safeParse(values);
      if (!result.success) return;
      onFormSuccess(result.data as Record<string, string>);
    };
    return (
      <form ref={formRef} onSubmit={handleSubmit}>
        {renderFields(form)}
      </form>
    );
  },
}));

const baseModel = (
  canonicalName: string,
  trainingType: FinetunableModel['trainingType'] = 'lora',
): FinetunableModel => ({
  canonicalName,
  trainingType,
  gpuCount: null,
  compatibleAccelerators: [],
  compatibleAcceleratorNames: [],
  hfTokenRequired: false,
  hyperparameters: {
    batchSize: null,
    epochs: null,
    learningRate: null,
    lora: null,
  },
});

function folderFile(relativePath: string, content: string): File {
  const name = relativePath.split('/').pop() ?? relativePath;
  const file = new File([content], name);
  Object.defineProperty(file, 'webkitRelativePath', {
    value: `my-lora/${relativePath}`,
    configurable: true,
  });
  return file;
}

const VALID_PEFT_CONFIG = JSON.stringify({
  r: 16,
  lora_alpha: 32,
  lora_dropout: 0.1,
  base_model_name_or_path: 'example-org/example-model',
});

const weightsFile = () => folderFile('adapter_model.safetensors', 'weights');

const selectFolder = async (files: File[]) => {
  const input = screen.getByTestId('onboard-lora-folder-input');
  fireEvent.change(input, { target: { files } });
  // Reading adapter_config.json/the manifest crosses a real (FileReader) async boundary, not
  // just a microtask, so waiting for the analyzing spinner to clear is what actually settles it.
  await waitFor(() =>
    expect(
      screen.queryByTestId('onboard-lora-analyzing'),
    ).not.toBeInTheDocument(),
  );
};

const onboardButton = () =>
  screen.getByRole('button', { name: 'onboard.actions.onboard' });

describe('OnboardLoraModal', () => {
  beforeEach(() => {
    vi.mocked(useAdapterCapableBaseModels).mockReturnValue({
      models: [baseModel('example-org/example-model')],
      isLoading: false,
      error: null,
    });
  });

  it('renders nothing when closed', () => {
    render(
      <OnboardLoraModal isOpen={false} onClose={vi.fn()} onSubmit={vi.fn()} />,
    );

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('offers a folder picker, not a file picker, when opened after being closed', () => {
    const props = { onClose: vi.fn(), onSubmit: vi.fn() };
    const { rerender } = render(<OnboardLoraModal isOpen={false} {...props} />);

    rerender(<OnboardLoraModal isOpen {...props} />);

    expect(screen.getByTestId('onboard-lora-folder-input')).toHaveAttribute(
      'webkitdirectory',
    );
  });

  it('disables Onboard until a folder is selected', () => {
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />);

    expect(onboardButton()).toBeDisabled();
  });

  it('lists what to fix and fires no request when the folder is missing a required file', async () => {
    const onSubmit = vi.fn();
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([weightsFile()]);

    expect(screen.getByTestId('onboard-lora-issues')).toBeInTheDocument();
    expect(
      screen.getByTestId('onboard-lora-folder-summary'),
    ).toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
    fireEvent.click(onboardButton());
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('previews manifest metadata read-only and submits it unchanged', async () => {
    const onSubmit = vi.fn();
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 16',
      'displayName: My Adapter',
      'description: A test adapter',
    ].join('\n');
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(screen.getByTestId('onboard-lora-preview')).toBeInTheDocument();
    expect(
      screen.getByTestId('onboard-lora-folder-summary'),
    ).toBeInTheDocument();
    const card = within(screen.getByTestId('onboard-lora-preview-card'));
    expect(card.getByText('My Adapter')).toBeInTheDocument();
    expect(card.getByText('A test adapter')).toBeInTheDocument();
    expect(card.getByText('example-org/example-model')).toBeInTheDocument();
    expect(card.getByText('16')).toBeInTheDocument();
    expect(screen.getByText('example-org/my-adapter')).toBeInTheDocument();
    expect(onboardButton()).toBeEnabled();

    fireEvent.click(onboardButton());

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const submission = onSubmit.mock.calls[0][0] as OnboardLoraSubmission;
    expect(submission.createRequest).toMatchObject({
      type: 'adapter',
      source: { type: 'upload' },
      modelId: 'example-org/my-adapter',
      compatibleWith: ['example-org/example-model'],
      rank: 16,
      displayName: 'My Adapter',
      description: 'A test adapter',
      hyperparameters: {
        batchSize: null,
        epochs: null,
        learningRate: null,
        lora: { rank: 16, alpha: 32, dropout: 0.1 },
      },
      files: ['adapter_config.json', 'adapter_model.safetensors'],
    });
  });

  it('submits the training settings an exported manifest recorded', async () => {
    const onSubmit = vi.fn();
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, EXPORTED_MANIFEST),
    ]);
    fireEvent.click(onboardButton());

    const submission = onSubmit.mock.calls[0][0] as OnboardLoraSubmission;
    expect(submission.createRequest.hyperparameters).toEqual({
      batchSize: 2,
      epochs: 3,
      learningRate: 1.5,
      lora: { rank: 16, alpha: 32, dropout: 0.1 },
    });
  });

  it('submits null for each training setting a manifest leaves out, keeping the one it recorded', async () => {
    const onSubmit = vi.fn();
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'hyperparameters:',
      '  batchSize: 4',
      '  epochs: null',
      '  learningRate: null',
      '  lora: null',
    ].join('\n');
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);
    fireEvent.click(onboardButton());

    const submission = onSubmit.mock.calls[0][0] as OnboardLoraSubmission;
    expect(submission.createRequest.hyperparameters).toEqual({
      batchSize: 4,
      epochs: null,
      learningRate: null,
      lora: { rank: 16, alpha: 32, dropout: 0.1 },
    });
  });

  it('requires an Adapter ID for a PEFT-only folder before Onboard is enabled', async () => {
    const onSubmit = vi.fn();
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    expect(screen.getByTestId('onboard-lora-peft-fields')).toBeInTheDocument();
    expect(
      screen.getByTestId('onboard-lora-folder-summary'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('onboard-lora-preview')).toBeInTheDocument();
    expect(
      screen.queryByTestId('onboard-lora-preview-card'),
    ).not.toBeInTheDocument();
    expect(screen.getByText('onboard.fields.rank')).toBeInTheDocument();
    expect(
      screen
        .getByTestId('onboard-lora-preview')
        .compareDocumentPosition(
          screen.getByLabelText('onboard.fields.adapterId'),
        ) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(onboardButton()).toBeEnabled();

    fireEvent.click(onboardButton());

    // Submitting with no Adapter ID fails the mocked form's zod validation silently (as
    // react-hook-form itself would, by surfacing field errors instead of calling onFormSuccess).
    expect(screen.getByLabelText('onboard.fields.adapterId')).toHaveValue('');
    expect(onSubmit).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('onboard.fields.adapterId'), {
      target: { value: 'not-an-org-name' },
    });
    fireEvent.click(onboardButton());
    expect(onSubmit).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText('onboard.fields.adapterId'), {
      target: { value: 'example-org/my-new-adapter' },
    });
    fireEvent.click(onboardButton());
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it('prefills the display name from the folder and the compatible model from the PEFT config, then submits a PEFT-only folder', async () => {
    const onSubmit = vi.fn();
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    expect(screen.getByLabelText('onboard.fields.displayName')).toHaveValue(
      'my-lora',
    );
    expect(screen.getByLabelText('onboard.fields.compatibleModel')).toHaveValue(
      'example-org/example-model',
    );

    fireEvent.change(screen.getByLabelText('onboard.fields.adapterId'), {
      target: { value: 'example-org/my-new-adapter' },
    });
    fireEvent.click(onboardButton());

    expect(onSubmit).toHaveBeenCalledTimes(1);
    const submission = onSubmit.mock.calls[0][0] as OnboardLoraSubmission;
    expect(submission.createRequest).toMatchObject({
      modelId: 'example-org/my-new-adapter',
      compatibleWith: ['example-org/example-model'],
      rank: 16,
      displayName: 'my-lora',
      hyperparameters: {
        lora: { rank: 16, alpha: 32, dropout: 0.1 },
      },
    });
  });

  it('warns instead of offering a choice when the catalog has no LoRA-capable base model', async () => {
    vi.mocked(useAdapterCapableBaseModels).mockReturnValue({
      models: [],
      isLoading: false,
      error: null,
    });
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    expect(
      screen.getByTestId('onboard-lora-no-compatible-models'),
    ).toBeInTheDocument();
    expect(
      screen.queryByLabelText('onboard.fields.compatibleModel'),
    ).not.toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
  });

  it('says the catalog failed to load instead of claiming no model is compatible', async () => {
    vi.mocked(useAdapterCapableBaseModels).mockReturnValue({
      models: [],
      isLoading: false,
      error: new Error('catalog unavailable'),
    });
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    expect(
      screen.getByTestId('onboard-lora-catalog-error'),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId('onboard-lora-no-compatible-models'),
    ).not.toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
  });

  it('still lets a manifest-described folder be onboarded when the catalog offers no base model', async () => {
    vi.mocked(useAdapterCapableBaseModels).mockReturnValue({
      models: [],
      isLoading: false,
      error: null,
    });
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 16',
    ].join('\n');
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(onboardButton()).toBeEnabled();
  });

  it('labels the spinner shown while the base model catalog loads', async () => {
    vi.mocked(useAdapterCapableBaseModels).mockReturnValue({
      models: [],
      isLoading: true,
      error: null,
    });
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={vi.fn()} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    expect(
      within(screen.getByTestId('onboard-lora-loading-models')).getByRole(
        'status',
        { name: 'onboard.loadingModels' },
      ),
    ).toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
  });

  it('closes without submitting when Cancel is pressed', async () => {
    const onClose = vi.fn();
    const onSubmit = vi.fn();
    render(<OnboardLoraModal isOpen onClose={onClose} onSubmit={onSubmit} />);
    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    fireEvent.click(
      screen.getByRole('button', { name: 'actions.cancel.title' }),
    );

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('forgets the previous folder when closed and reopened', async () => {
    const props = { onClose: vi.fn(), onSubmit: vi.fn() };
    const { rerender } = render(<OnboardLoraModal isOpen {...props} />);
    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);
    expect(screen.getByTestId('onboard-lora-peft-fields')).toBeInTheDocument();

    rerender(<OnboardLoraModal isOpen={false} {...props} />);
    rerender(<OnboardLoraModal isOpen {...props} />);

    expect(screen.getByText('onboard.folder.none')).toBeInTheDocument();
    expect(
      screen.queryByTestId('onboard-lora-preview'),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId('onboard-lora-peft-fields'),
    ).not.toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
  });

  it('starts empty after a submit closes the modal and it is reopened', async () => {
    const onSubmit = vi.fn();
    const Harness = ({ isOpen }: { isOpen: boolean }) => (
      <OnboardLoraModal isOpen={isOpen} onClose={vi.fn()} onSubmit={onSubmit} />
    );
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 16',
    ].join('\n');
    const { rerender } = render(<Harness isOpen />);
    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);
    fireEvent.click(onboardButton());
    expect(onSubmit).toHaveBeenCalledTimes(1);

    // The page closes the modal itself after handing the submission off.
    rerender(<Harness isOpen={false} />);
    rerender(<Harness isOpen />);

    expect(screen.getByText('onboard.folder.none')).toBeInTheDocument();
    expect(
      screen.queryByTestId('onboard-lora-preview'),
    ).not.toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
    fireEvent.click(onboardButton());
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it('rejects an invalid manifest and fires no request', async () => {
    const onSubmit = vi.fn();
    render(<OnboardLoraModal isOpen onClose={vi.fn()} onSubmit={onSubmit} />);

    await selectFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, 'rank: 32'),
    ]);

    expect(screen.getByTestId('onboard-lora-issues')).toBeInTheDocument();
    expect(onboardButton()).toBeDisabled();
    expect(onSubmit).not.toHaveBeenCalled();
  });
});
