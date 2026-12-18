// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';

import { SecretProjectAssignedTo } from '@/components/features/secrets/SecretProjectAssignedTo';

describe('SecretProjectAssignedTo', () => {
  it('renders no-data when secret is undefined', () => {
    render(<SecretProjectAssignedTo />);
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('renders single project name when assigned to one project', () => {
    render(
      <SecretProjectAssignedTo
        secret={
          {
            id: 's1',
            name: 'secret',
            projectSecrets: [
              {
                id: 'ps1',
                project: { id: 'p1', name: 'Project One' },
              },
            ],
          } as any
        }
      />,
    );
    expect(screen.getByText('Project One')).toBeInTheDocument();
  });

  it('renders project count summary when assigned to multiple projects', () => {
    render(
      <SecretProjectAssignedTo
        secret={
          {
            id: 's1',
            name: 'secret',
            projectSecrets: [
              { id: 'ps1', project: { id: 'p1', name: 'Project One' } },
              { id: 'ps2', project: { id: 'p2', name: 'Project Two' } },
              { id: 'ps3', project: undefined },
            ],
          } as any
        }
      />,
    );
    expect(screen.getByText('3 projects')).toBeInTheDocument();
  });
});
