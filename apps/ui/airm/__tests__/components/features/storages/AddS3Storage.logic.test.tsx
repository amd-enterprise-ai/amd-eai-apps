// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import { AddS3Storage } from '@/components/features/storages/AddS3Storage';
import { SecretStatus } from '@/types/enums/secrets';
import { StorageType } from '@/types/enums/storages';
import { SecretUseCase } from '@amdenterpriseai/types';

const mockCreateStorage = vi.fn();
const mockInvalidateQueries = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockUseQuery = vi.fn();
const mockUseMutation = vi.fn();

let lastDrawerProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/services/app', () => ({
  createStorage: (...args: any[]) => mockCreateStorage(...args),
  fetchSecrets: vi.fn(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({
    toast: {
      success: mockToastSuccess,
      error: mockToastError,
    },
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
    useQueryClient: () => ({
      invalidateQueries: mockInvalidateQueries,
    }),
    useMutation: (cfg: any) => mockUseMutation(cfg),
  };
});

vi.mock('@amdenterpriseai/components', () => ({
  DrawerForm: (props: any) => {
    lastDrawerProps = props;
    return <div>{props.renderFields({})}</div>;
  },
  FormFieldComponent: ({ formField }: any) => {
    if (formField.name === 'projectIds' && formField.component) {
      formField.component({ name: 'projectIds' });
    }
    return <div>{formField.name}</div>;
  },
  FormSelect: (props: any) => {
    return <div>{props.children}</div>;
  },
  Link: ({ children }: any) => <span>{children}</span>,
  SelectItem: ({ children }: any) => <div>{children}</div>,
}));

describe('AddS3Storage logic coverage', () => {
  const project = { id: 'p1', name: 'Project 1' } as any;
  const s3Secret = {
    id: 's1',
    name: 'S3 Secret',
    status: SecretStatus.DELETING,
    useCase: SecretUseCase.S3,
  } as any;

  beforeEach(() => {
    vi.clearAllMocks();
    lastDrawerProps = undefined;
    mockUseQuery.mockImplementation((cfg: any) => ({
      data: cfg.initialData,
    }));
    mockUseMutation.mockImplementation((cfg: any) => ({
      isPending: false,
      mutate: async (payload: any) => {
        await cfg.mutationFn(payload);
        cfg.onSuccess?.();
      },
    }));
  });

  it('covers project-specific submit and mutation success branch', async () => {
    render(
      <AddS3Storage
        isOpen
        project={project}
        storages={[]}
        secrets={[s3Secret]}
        onClose={vi.fn()}
        openAddSecret={vi.fn()}
      />,
    );

    expect(lastDrawerProps.defaultValues.projectIds).toEqual(['p1']);

    await lastDrawerProps.onFormSuccess({
      projectIds: ['ignored'],
      name: 'storage-1',
      secretId: 's1',
      bucketUrl: 'http://bucket.example.com',
      accessKeyName: '',
      secretKeyName: '',
    });

    expect(mockCreateStorage).toHaveBeenCalledWith(
      expect.objectContaining({
        projectIds: ['p1'],
        type: StorageType.S3,
      }),
    );
    expect(mockInvalidateQueries).toHaveBeenCalledWith({
      queryKey: ['project-storages', 'p1'],
    });
  });

  it('covers schema preprocess branch for comma-delimited projectIds string', () => {
    render(
      <AddS3Storage
        isOpen
        projects={[project]}
        storages={[]}
        secrets={[{ ...s3Secret, status: SecretStatus.UNASSIGNED }]}
        onClose={vi.fn()}
        openAddSecret={vi.fn()}
      />,
    );

    const parsed = lastDrawerProps.validationSchema.safeParse({
      projectIds: 'p1,p2',
      secretId: 's1',
      type: StorageType.S3,
      bucketUrl: 'http://bucket.example.com',
      accessKeyName: '',
      secretKeyName: '',
      name: 'storage-1',
    });

    expect(parsed.success).toBe(true);
    if (!parsed.success) {
      throw new Error('expected parse success');
    }
    expect(parsed.data.projectIds).toEqual(['p1', 'p2']);

    const parsedFallback = lastDrawerProps.validationSchema.safeParse({
      projectIds: '',
      secretId: 's1',
      type: StorageType.S3,
      bucketUrl: 'http://bucket.example.com',
      accessKeyName: '',
      secretKeyName: '',
      name: 'storage-1',
    });
    expect(parsedFallback.success).toBe(true);
    if (!parsedFallback.success) {
      throw new Error('expected fallback parse success');
    }
    expect(parsedFallback.data.projectIds).toEqual([]);
  });
});
