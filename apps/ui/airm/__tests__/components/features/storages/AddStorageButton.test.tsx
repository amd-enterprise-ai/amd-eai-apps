// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';

import AddStorageButton from '@/components/features/storages/AddStorageButton';

const mockHandlers = {
  S3: vi.fn(),
};

describe('AddStorageButton', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders default add label when not in project', () => {
    render(<AddStorageButton storageTypes={mockHandlers} />);
    expect(screen.getByText('actions.add.label')).toBeInTheDocument();
  });

  it('renders project-specific label when inProject is true', () => {
    render(<AddStorageButton storageTypes={mockHandlers} inProject />);
    expect(
      screen.getByText('actions.addProjectStorage.label'),
    ).toBeInTheDocument();
  });
});
