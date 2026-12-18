// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render } from '@testing-library/react';

import { DeleteStorageModal } from '@/components/features/storages/DeleteStorageModal';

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
    useQueryClient: () => ({ invalidateQueries: vi.fn() }),
    useMutation: (cfg: any) => {
      latestMutationConfig = cfg;
      return { mutate: vi.fn(), isPending: false };
    },
  };
});

vi.mock('@/services/app', () => ({
  deleteStorage: vi.fn(),
  deleteProjectStorage: vi.fn(),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ConfirmationModal: () => <div>modal</div>,
}));

describe('DeleteStorageModal logic coverage', () => {
  beforeEach(() => {
    latestMutationConfig = undefined;
  });

  it('covers mutation guard when storage is null', async () => {
    render(<DeleteStorageModal isOpen onOpenChange={vi.fn()} storage={null} />);

    await expect(latestMutationConfig.mutationFn()).rejects.toThrow(
      'Storage is null',
    );
  });
});
