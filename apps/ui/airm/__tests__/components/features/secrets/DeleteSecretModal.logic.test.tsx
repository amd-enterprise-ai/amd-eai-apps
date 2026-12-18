// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render } from '@testing-library/react';

import DeleteSecretModal from '@/components/features/secrets/DeleteSecretModal';

let latestMutationConfig: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { success: vi.fn(), error: vi.fn() } }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({
      invalidateQueries: vi.fn().mockResolvedValue(undefined),
    }),
    useMutation: (cfg: any) => {
      latestMutationConfig = cfg;
      return { mutate: vi.fn(), isPending: false };
    },
  };
});

vi.mock('@/services/app', () => ({
  deleteSecret: vi.fn(),
  deleteProjectSecret: vi.fn(),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ConfirmationModal: () => <div>modal</div>,
}));

describe('DeleteSecretModal logic coverage', () => {
  beforeEach(() => {
    latestMutationConfig = undefined;
  });

  it('covers mutation guard when secret is null', async () => {
    render(
      <DeleteSecretModal
        isOpen
        onOpenChange={vi.fn()}
        secret={null}
        queryKeyToInvalidate={['secrets']}
      />,
    );

    await expect(latestMutationConfig.mutationFn()).rejects.toThrow(
      'Secret is null',
    );
  });
});
