// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import type React from 'react';

import { ProjectSecretsTable } from '@/components/features/projects/ProjectSecretsTable';
import { ProjectSecretStatus } from '@/types/enums/secrets';
import { SecretUseCase, SecretsTableField } from '@amdenterpriseai/types';

let latestTableProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ClientSideDataTable: (props: any) => {
    latestTableProps = props;
    return <div>table</div>;
  },
  DateDisplay: ({ date }: { date: string }) => <span>{date}</span>,
  StatusDisplay: ({ additionalProps }: { additionalProps?: unknown }) => (
    <span>{additionalProps ? 'status-has-help' : 'status-no-help'}</span>
  ),
  StatusError: ({ statusReason }: { statusReason?: string | null }) => (
    <span>{statusReason ?? 'no-reason'}</span>
  ),
}));

describe('ProjectSecretsTable logic coverage', () => {
  beforeEach(() => {
    latestTableProps = undefined;
  });

  it('covers comparator callbacks and use-case fallback renderer', () => {
    const items = [
      {
        id: 'a',
        status: ProjectSecretStatus.SYNCED,
        statusReason: null,
        updatedAt: '2026-01-01T00:00:00.000Z',
        secret: {
          name: 'alpha',
          type: 'Opaque',
          useCase: null,
          scope: 'PROJECT',
        },
      },
      {
        id: 'b',
        status: ProjectSecretStatus.SYNCED,
        statusReason: null,
        updatedAt: '2026-01-02T00:00:00.000Z',
        secret: {
          name: 'beta',
          type: 'DockerConfigJson',
          useCase: 'OTHER' as any,
          scope: 'PROJECT',
        },
      },
    ] as any;

    render(<ProjectSecretsTable isLoading={false} projectSecrets={items} />);

    expect(
      latestTableProps.customComparator[SecretsTableField.NAME](
        items[0],
        items[1],
      ),
    ).toBeLessThan(0);
    expect(
      latestTableProps.customComparator[SecretsTableField.TYPE](
        items[0],
        items[1],
      ),
    ).toBeGreaterThan(0);

    const useCaseNode = latestTableProps.customRenderers[
      SecretsTableField.USE_CASE
    ](items[0]);
    render(<div>{useCaseNode}</div>);
    expect(
      screen.getByText(`useCase.${SecretUseCase.GENERIC}`),
    ).toBeInTheDocument();
  });
});
