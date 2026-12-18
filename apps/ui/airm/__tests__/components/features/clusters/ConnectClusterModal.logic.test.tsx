// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, fireEvent, render, screen } from '@testing-library/react';

import ConnectClusterModal from '@/components/features/clusters/ConnectClusterModal';

const mockInvalidateQueries = vi.fn();
const mockToastError = vi.fn();
const mockUseMutation = vi.fn();

let latestMutationConfig: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: { error: mockToastError } }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQueryClient: () => ({ invalidateQueries: mockInvalidateQueries }),
    useMutation: (cfg: any) => {
      latestMutationConfig = cfg;
      return mockUseMutation(cfg);
    },
  };
});

vi.mock('@/services/app', () => ({
  addCluster: vi.fn(),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({ onPress, children }: any) => (
    <button onClick={onPress}>{children}</button>
  ),
  Alert: ({ description }: any) => <div>{description}</div>,
  Checkbox: ({ children }: any) => <label>{children}</label>,
  CopySnippet: ({ value }: { value: string }) => <div>{value}</div>,
  StepModal: ({ onCancel }: { onCancel: () => void }) => (
    <button onClick={onCancel}>cancel-modal</button>
  ),
}));

describe('ConnectClusterModal logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    latestMutationConfig = undefined;
    mockUseMutation.mockImplementation(() => ({
      mutate: vi.fn(),
      isPending: false,
    }));
  });

  it('covers onSuccess branch when step modal ref is not available', () => {
    render(<ConnectClusterModal onOpenChange={vi.fn()} isOpen />);
    act(() => {
      latestMutationConfig.onSuccess({
        id: 'cluster-id-1',
        userSecret: 'issued-token',
      });
    });
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['clusters'],
    });
  });

  it('covers handleClose branch when onOpenChange is undefined', () => {
    render(<ConnectClusterModal onOpenChange={undefined as any} isOpen />);
    fireEvent.click(screen.getByText('cancel-modal'));
    expect(screen.getByText('cancel-modal')).toBeInTheDocument();
  });
});
