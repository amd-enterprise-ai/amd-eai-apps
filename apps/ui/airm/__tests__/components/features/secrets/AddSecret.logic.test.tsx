// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';

import { AddSecret } from '@/components/features/secrets/AddSecret';
import { SecretScope, SecretType } from '@/types/enums/secrets';
import { SecretUseCase } from '@amdenterpriseai/types';

const mockMutate = vi.fn();

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { success: vi.fn(), error: vi.fn() } }),
}));

vi.mock('@/services/app', () => ({
  createSecret: vi.fn(),
  createProjectSecret: vi.fn(),
}));

vi.mock('yaml', () => ({
  parseAllDocuments: vi.fn(() => [{}]),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useMutation: () => ({
      mutate: mockMutate,
      isPending: false,
    }),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  DrawerForm: ({ onFormSuccess }: { onFormSuccess: (values: any) => void }) => (
    <button
      onClick={() =>
        onFormSuccess({
          type: SecretType.EXTERNAL_SECRET,
          scope: SecretScope.ORGANIZATION,
          projectIds: [],
          manifest: 'manifest',
          useCase: undefined,
        })
      }
    >
      submit
    </button>
  ),
  FormFieldComponent: () => null,
  FormSelect: () => null,
  SelectItem: () => null,
  Textarea: () => null,
  cn: (...classes: string[]) => classes.filter(Boolean).join(' '),
}));

describe('AddSecret logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('uses fallbacks when YAML doc has no toJSON/metadata and useCase is missing', () => {
    render(
      <AddSecret
        isOpen
        projects={[]}
        secrets={[]}
        defaultScope={SecretScope.ORGANIZATION}
        scopeSelectDisabled={false}
        projectSelectDisabled={false}
        onCreateSuccess={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByText('submit'));
    expect(mockMutate).toHaveBeenCalledWith({
      type: SecretType.EXTERNAL_SECRET,
      name: '',
      useCase: SecretUseCase.GENERIC,
      scope: SecretScope.ORGANIZATION,
      projectIds: [],
      manifest: 'manifest',
    });
  });
});
