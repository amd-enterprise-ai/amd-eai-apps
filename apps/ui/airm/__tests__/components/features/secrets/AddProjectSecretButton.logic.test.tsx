// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render } from '@testing-library/react';

import AddProjectSecretButton from '@/components/features/secrets/AddProjectSecretButton';

const mockUseAccessControl = vi.fn();
let latestDropdownMenuProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (k: string) => k }),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ActionButton: ({ children }: any) => <button>{children}</button>,
  Dropdown: ({ children }: any) => <div>{children}</div>,
  DropdownTrigger: ({ children }: any) => <div>{children}</div>,
  DropdownMenu: (props: any) => {
    latestDropdownMenuProps = props;
    return <div>{props.children}</div>;
  },
  DropdownItem: ({ children }: any) => <div>{children}</div>,
}));

describe('AddProjectSecretButton logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    latestDropdownMenuProps = undefined;
  });

  it('uses empty disabledKeys for administrators', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    render(
      <AddProjectSecretButton
        onOpenProjectSecret={vi.fn()}
        onOpenProjectAssignment={vi.fn()}
      />,
    );
    expect(latestDropdownMenuProps.disabledKeys).toEqual([]);
  });

  it('disables assignment option for non-administrators', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(
      <AddProjectSecretButton
        onOpenProjectSecret={vi.fn()}
        onOpenProjectAssignment={vi.fn()}
      />,
    );
    expect(latestDropdownMenuProps.disabledKeys).toEqual([
      'add-project-assignment',
    ]);
  });
});
