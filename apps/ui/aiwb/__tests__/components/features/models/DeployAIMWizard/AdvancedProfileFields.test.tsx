// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import React from 'react';
import { useForm, FormProvider } from 'react-hook-form';
import { vi } from 'vitest';

import { AdvancedProfileFields } from '@/components/features/models/DeployAIMWizard/AdvancedProfileFields';
import type { DeployAIMFormValues } from '@/components/features/models/DeployAIMWizard/types';
import {
  ADVANCED_PARAM_AUTOMATIC,
  ADVANCED_PROFILE_CUSTOM,
} from '@/lib/app/aims/filterProfilesByAdvancedParams';
import type { AIMClusterProfile } from '@/types/aims';
import wrapper from '@/__tests__/ProviderWrapper';
import { getInferenceProfileYaml } from '@/lib/app/inference';
import { saveProfileYaml } from '@/lib/app/saveProfileYaml';

import { createMockProfile, formValues } from './fixtures';

vi.mock('@/lib/app/inference', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/app/inference')>()),
  getInferenceProfileYaml: vi.fn(),
}));

vi.mock('@/lib/app/saveProfileYaml', () => ({ saveProfileYaml: vi.fn() }));

const mockProfiles: AIMClusterProfile[] = [
  createMockProfile(
    { acceleratorModel: 'MI300X', acceleratorCount: 2, precision: 'fp16' },
    'profile-latency',
  ),
  createMockProfile(
    {
      acceleratorModel: 'MI250X',
      acceleratorCount: 1,
      metric: 'throughput',
      precision: 'bf16',
    },
    'profile-throughput',
  ),
];

const defaultAdvancedOptions = {
  optimizationClasses: ['optimized'],
  gpuModels: ['MI250X', 'MI300X'],
  precisions: ['bf16', 'fp16'],
  gpuCounts: ['1', '2'],
  profiles: mockProfiles,
};

const FormWrapper = ({
  defaultValues,
  filteredProfiles = mockProfiles,
  noProfileMatches = false,
  children,
}: {
  defaultValues?: Partial<DeployAIMFormValues>;
  filteredProfiles?: AIMClusterProfile[];
  noProfileMatches?: boolean;
  children?: (
    form: ReturnType<typeof useForm<DeployAIMFormValues>>,
  ) => React.ReactNode;
}) => {
  const form = useForm<DeployAIMFormValues>({
    defaultValues: {
      ...formValues,
      optimizationClass: ADVANCED_PARAM_AUTOMATIC,
      gpuModel: ADVANCED_PARAM_AUTOMATIC,
      precision: ADVANCED_PARAM_AUTOMATIC,
      gpuCount: ADVANCED_PARAM_AUTOMATIC,
      profileName: ADVANCED_PARAM_AUTOMATIC,
      ...defaultValues,
    },
    shouldUnregister: true,
  });

  return (
    <FormProvider {...form}>
      <AdvancedProfileFields
        form={form}
        advancedProfileOptions={defaultAdvancedOptions}
        filteredProfiles={filteredProfiles}
        noProfileMatches={noProfileMatches}
      />
      {children?.(form)}
    </FormProvider>
  );
};

describe('AdvancedProfileFields', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders the four filter selects and profile table', () => {
    render(<FormWrapper />, { wrapper });

    expect(
      screen.getByRole('button', {
        name: /deployAIM\.fields\.advancedProfileParams\.optimizationClass/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole('button', {
        name: /deployAIM\.fields\.advancedProfileParams\.gpu$/,
      }).length,
    ).toBeGreaterThan(0);
    expect(
      screen.getByRole('button', {
        name: /deployAIM\.fields\.advancedProfileParams\.precision/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', {
        name: /deployAIM\.fields\.advancedProfileParams\.gpuCount/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId('deployAimAdvancedProfileTable'),
    ).toBeInTheDocument();
  });

  it('renders sortable column headers and profile rows', () => {
    render(<FormWrapper />, { wrapper });

    expect(
      screen.getByRole('columnheader', {
        name: /deployAIM\.fields\.advancedProfileParams\.gpu/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('columnheader', {
        name: /deployAIM\.fields\.advancedProfileParams\.precision/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('columnheader', {
        name: /deployAIM\.fields\.advancedProfileParams\.metric/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('columnheader', {
        name: /deployAIM\.fields\.advancedProfileParams\.class/,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText('MI300X × 2')).toBeInTheDocument();
    expect(screen.getByText('MI250X × 1')).toBeInTheDocument();
    expect(
      screen.getByRole('radio', {
        name: 'deployAIM.fields.advancedProfileParams.automaticSelection',
      }),
    ).toBeChecked();
  });

  it('selects Automatic by default when profileName is ADVANCED_PARAM_AUTOMATIC', () => {
    render(<FormWrapper />, { wrapper });

    expect(
      screen.getByRole('radio', {
        name: 'deployAIM.fields.advancedProfileParams.automaticSelection',
      }),
    ).toBeChecked();
    expect(screen.getByRole('radio', { name: /MI300X × 2/ })).not.toBeChecked();
  });

  it('updates optimizationClass when a filter select option is chosen', async () => {
    let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;

    render(
      <FormWrapper>
        {(form) => {
          formRef = form;
          return null;
        }}
      </FormWrapper>,
      { wrapper },
    );

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', {
          name: /deployAIM\.fields\.advancedProfileParams\.optimizationClass/,
        }),
      );
    });

    await act(async () => {
      fireEvent.click(screen.getByRole('option', { name: 'optimized' }));
    });

    await waitFor(() => {
      expect(formRef?.getValues('optimizationClass')).toBe('optimized');
    });
  });

  it('updates profileName when a profile row is clicked', async () => {
    let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;

    render(
      <FormWrapper>
        {(form) => {
          formRef = form;
          return null;
        }}
      </FormWrapper>,
      { wrapper },
    );

    const profileRow = screen.getByRole('row', { name: /MI300X × 2/ });
    await act(async () => {
      fireEvent.click(profileRow);
    });

    await waitFor(() => {
      expect(formRef?.getValues('profileName')).toBe('profile-latency');
    });
  });

  it('updates profileName when a profile radio is selected', async () => {
    let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;

    render(
      <FormWrapper>
        {(form) => {
          formRef = form;
          return null;
        }}
      </FormWrapper>,
      { wrapper },
    );

    const profileRadio = screen.getByRole('radio', {
      name: /MI300X × 2/,
    });
    await act(async () => {
      fireEvent.click(profileRadio);
    });

    await waitFor(() => {
      expect(formRef?.getValues('profileName')).toBe('profile-latency');
    });
  });

  it('reorders profile rows when a sortable column header is clicked', async () => {
    render(<FormWrapper />, { wrapper });

    const getProfileRowTexts = () =>
      screen
        .getAllByRole('row')
        .slice(3)
        .map((row) => row.textContent ?? '');

    expect(getProfileRowTexts()[0]).toContain('MI250X × 1');
    expect(getProfileRowTexts()[1]).toContain('MI300X × 2');

    await act(async () => {
      fireEvent.click(
        screen.getByRole('columnheader', {
          name: /deployAIM\.fields\.advancedProfileParams\.precision/,
        }),
      );
    });

    await waitFor(() => {
      const rows = getProfileRowTexts();
      expect(rows[0]).toContain('bf16');
      expect(rows[1]).toContain('fp16');
    });
  });

  it('persists filter values when fields remount after hiding', async () => {
    let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;

    const ToggleWrapper = () => {
      const [showAdvanced, setShowAdvanced] = React.useState(true);
      const form = useForm<DeployAIMFormValues>({
        defaultValues: {
          ...formValues,
          optimizationClass: ADVANCED_PARAM_AUTOMATIC,
          gpuModel: ADVANCED_PARAM_AUTOMATIC,
          precision: ADVANCED_PARAM_AUTOMATIC,
          gpuCount: ADVANCED_PARAM_AUTOMATIC,
          profileName: ADVANCED_PARAM_AUTOMATIC,
        },
        shouldUnregister: true,
      });
      formRef = form;

      return (
        <FormProvider {...form}>
          <button type="button" onClick={() => setShowAdvanced((v) => !v)}>
            toggle-advanced
          </button>
          {showAdvanced ? (
            <AdvancedProfileFields
              form={form}
              advancedProfileOptions={defaultAdvancedOptions}
              filteredProfiles={mockProfiles}
              noProfileMatches={false}
            />
          ) : null}
        </FormProvider>
      );
    };

    render(<ToggleWrapper />, { wrapper });

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', {
          name: /deployAIM\.fields\.advancedProfileParams\.optimizationClass/,
        }),
      );
    });

    await act(async () => {
      fireEvent.click(screen.getByRole('option', { name: 'optimized' }));
    });

    await waitFor(() => {
      expect(formRef?.getValues('optimizationClass')).toBe('optimized');
    });

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'toggle-advanced' }));
    });

    expect(
      screen.queryByTestId('deployAimAdvancedProfileTable'),
    ).not.toBeInTheDocument();
    expect(formRef?.getValues('optimizationClass')).toBe('optimized');

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'toggle-advanced' }));
    });

    await waitFor(() => {
      expect(
        screen.getByTestId('deployAimAdvancedProfileTable'),
      ).toBeInTheDocument();
    });

    await act(async () => {
      fireEvent.click(
        screen.getByRole('button', {
          name: /deployAIM\.fields\.advancedProfileParams\.optimizationClass/,
        }),
      );
    });

    await waitFor(() => {
      expect(screen.getByRole('option', { name: 'optimized' })).toHaveAttribute(
        'aria-selected',
        'true',
      );
    });
  });
  describe('profile download', () => {
    it('downloads the profile of a row without selecting the row', async () => {
      const exported = { profileName: 'profile-latency', content: 'aim_id: x' };
      vi.mocked(getInferenceProfileYaml).mockResolvedValue(exported);
      let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;
      render(
        <FormWrapper>
          {(form) => {
            formRef = form;
            return null;
          }}
        </FormWrapper>,
        { wrapper },
      );

      await act(async () => {
        fireEvent.click(
          screen.getByTestId('deployAimProfileDownload-profile-latency'),
        );
      });

      await waitFor(() => {
        expect(saveProfileYaml).toHaveBeenCalledWith(exported);
      });
      expect(getInferenceProfileYaml).toHaveBeenCalledWith('profile-latency');
      expect(formRef?.getValues('profileName')).toBe(ADVANCED_PARAM_AUTOMATIC);
    });

    it('offers a download button only for catalog profiles', () => {
      render(<FormWrapper />, { wrapper });

      expect(screen.getAllByTestId(/^deployAimProfileDownload-/)).toHaveLength(
        mockProfiles.length,
      );
    });

    it('saves nothing when the export fails', async () => {
      vi.mocked(getInferenceProfileYaml).mockRejectedValue(new Error('boom'));
      render(<FormWrapper />, { wrapper });

      await act(async () => {
        fireEvent.click(
          screen.getByTestId('deployAimProfileDownload-profile-latency'),
        );
      });

      await waitFor(() => {
        expect(getInferenceProfileYaml).toHaveBeenCalled();
      });
      expect(saveProfileYaml).not.toHaveBeenCalled();
    });
  });

  describe('custom profile row', () => {
    const chooseLabel =
      'deployAIM.fields.advancedProfileParams.customProfileChoose';
    const clearLabel =
      'deployAIM.fields.advancedProfileParams.customProfileClear';

    it('hides the upload controls until the custom row is selected', async () => {
      render(<FormWrapper />, { wrapper });

      expect(
        screen.queryByRole('button', { name: chooseLabel }),
      ).not.toBeInTheDocument();

      await act(async () => {
        fireEvent.click(
          screen.getByRole('radio', {
            name: 'deployAIM.fields.advancedProfileParams.customProfile',
          }),
        );
      });

      expect(
        await screen.findByRole('button', { name: chooseLabel }),
      ).toBeInTheDocument();
    });

    it('stores the picked file and shows its name beside a clear button', async () => {
      let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;
      render(
        <FormWrapper defaultValues={{ profileName: ADVANCED_PROFILE_CUSTOM }}>
          {(form) => {
            formRef = form;
            return null;
          }}
        </FormWrapper>,
        { wrapper },
      );

      expect(
        screen.queryByRole('button', { name: clearLabel }),
      ).not.toBeInTheDocument();

      const file = new File(['name: edited'], 'edited.yaml', {
        type: 'application/x-yaml',
      });
      // jsdom's File does not implement text().
      Object.defineProperty(file, 'text', {
        value: async () => 'name: edited',
      });
      await act(async () => {
        fireEvent.change(screen.getByTestId('deployAimProfileYaml'), {
          target: { files: [file] },
        });
      });

      await waitFor(() => {
        expect(formRef?.getValues('profileYaml')).toBe('name: edited');
      });
      expect(formRef?.getValues('profileYamlFileName')).toBe('edited.yaml');
      expect(screen.getByText('edited.yaml')).toBeInTheDocument();

      await act(async () => {
        fireEvent.click(screen.getByRole('button', { name: clearLabel }));
      });

      await waitFor(() => {
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
      });
      expect(screen.queryByText('edited.yaml')).not.toBeInTheDocument();
    });

    describe('file checks', () => {
      const errorTestId = 'deployAimProfileYamlError';
      const emptyMessage =
        'deployAIM.fields.advancedProfileParams.customProfileEmpty';
      const tooLargeMessage =
        'deployAIM.fields.advancedProfileParams.customProfileTooLarge';
      let formRef: ReturnType<typeof useForm<DeployAIMFormValues>> | undefined;
      const makeFile = (text: string, name: string, size = text.length) => {
        const file = new File([text], name, { type: 'application/x-yaml' });
        // jsdom's File does not implement text().
        const readText = vi.fn(async () => text);
        Object.defineProperty(file, 'text', { value: readText });
        Object.defineProperty(file, 'size', { value: size });
        return { file, readText };
      };
      const pick = async (file: File) => {
        await act(async () => {
          fireEvent.change(screen.getByTestId('deployAimProfileYaml'), {
            target: { files: [file] },
          });
        });
      };
      beforeEach(() => {
        formRef = undefined;
        render(
          <FormWrapper defaultValues={{ profileName: ADVANCED_PROFILE_CUSTOM }}>
            {(form) => {
              formRef = form;
              return null;
            }}
          </FormWrapper>,
          { wrapper },
        );
      });

      it('rejects an empty file with an alert and keeps the profile unset', async () => {
        await pick(makeFile('', 'empty.yaml').file);

        expect(await screen.findByTestId(errorTestId)).toHaveTextContent(
          emptyMessage,
        );
        expect(screen.getByRole('alert')).toBeInTheDocument();
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
        expect(formRef?.getValues('profileYamlFileName')).toBeUndefined();
        expect(screen.queryByText('empty.yaml')).not.toBeInTheDocument();
      });

      it('drops the alert once another profile row is chosen', async () => {
        await pick(makeFile('', 'empty.yaml').file);
        expect(await screen.findByTestId(errorTestId)).toBeInTheDocument();

        await act(async () => {
          formRef?.setValue('profileName', ADVANCED_PARAM_AUTOMATIC);
        });

        expect(screen.queryByTestId(errorTestId)).not.toBeInTheDocument();
      });

      it('does not bring the alert back when the custom row is chosen again', async () => {
        await pick(makeFile('', 'empty.yaml').file);
        expect(await screen.findByTestId(errorTestId)).toBeInTheDocument();

        await act(async () => {
          formRef?.setValue('profileName', ADVANCED_PARAM_AUTOMATIC);
        });
        await act(async () => {
          formRef?.setValue('profileName', ADVANCED_PROFILE_CUSTOM);
        });

        expect(screen.queryByTestId(errorTestId)).not.toBeInTheDocument();
      });

      it('rejects a whitespace-only file the same way', async () => {
        await pick(makeFile('  \n\t\n', 'blank.yaml').file);

        expect(await screen.findByTestId(errorTestId)).toHaveTextContent(
          emptyMessage,
        );
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
        expect(formRef?.getValues('profileYamlFileName')).toBeUndefined();
      });

      it('tells the user when the file cannot be read and keeps the profile unset', async () => {
        const { file, readText } = makeFile('name: x', 'gone.yaml');
        readText.mockRejectedValueOnce(new Error('NotReadableError'));

        await pick(file);

        expect(await screen.findByTestId(errorTestId)).toHaveTextContent(
          'deployAIM.fields.advancedProfileParams.customProfileUnreadable',
        );
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
        expect(formRef?.getValues('profileYamlFileName')).toBeUndefined();
      });

      it('rejects a file over 64 KiB without reading it', async () => {
        const { file, readText } = makeFile(
          'name: big',
          'big.yaml',
          64 * 1024 + 1,
        );

        await pick(file);

        expect(await screen.findByTestId(errorTestId)).toHaveTextContent(
          tooLargeMessage,
        );
        expect(readText).not.toHaveBeenCalled();
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
        expect(formRef?.getValues('profileYamlFileName')).toBeUndefined();
      });

      it('accepts a file of exactly 64 KiB', async () => {
        const { file } = makeFile('name: edge', 'edge.yaml', 64 * 1024);

        await pick(file);

        await waitFor(() => {
          expect(formRef?.getValues('profileYaml')).toBe('name: edge');
        });
        expect(screen.queryByTestId(errorTestId)).not.toBeInTheDocument();
      });

      it('removes the alert when a valid file is picked after an error', async () => {
        await pick(makeFile('', 'empty.yaml').file);
        expect(await screen.findByTestId(errorTestId)).toBeInTheDocument();

        await pick(makeFile('name: ok', 'ok.yaml').file);

        await waitFor(() => {
          expect(screen.queryByTestId(errorTestId)).not.toBeInTheDocument();
        });
        expect(formRef?.getValues('profileYaml')).toBe('name: ok');
        expect(screen.getByText('ok.yaml')).toBeInTheDocument();
      });

      it('ignores a slow earlier read that finishes after a later pick', async () => {
        const slow = makeFile('name: slow', 'slow.yaml');
        let finishSlowRead: (text: string) => void = () => {};
        slow.readText.mockImplementation(
          () => new Promise<string>((resolve) => (finishSlowRead = resolve)),
        );

        await pick(slow.file);
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
        await pick(makeFile('name: fast', 'fast.yaml').file);
        await waitFor(() => {
          expect(formRef?.getValues('profileYaml')).toBe('name: fast');
        });
        await act(async () => finishSlowRead('name: slow'));

        expect(formRef?.getValues('profileYaml')).toBe('name: fast');
        expect(formRef?.getValues('profileYamlFileName')).toBe('fast.yaml');
      });

      it('replaces the alert and forgets an accepted file when a later pick is rejected', async () => {
        await pick(makeFile('name: ok', 'ok.yaml').file);
        await waitFor(() => {
          expect(formRef?.getValues('profileYaml')).toBe('name: ok');
        });

        await pick(makeFile('x', 'big.yaml', 64 * 1024 + 1).file);

        expect(await screen.findByTestId(errorTestId)).toHaveTextContent(
          tooLargeMessage,
        );
        expect(formRef?.getValues('profileYaml')).toBeUndefined();
        expect(screen.queryByText('ok.yaml')).not.toBeInTheDocument();
      });
    });
  });
});
