// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { ReactNode } from 'react';

import { ActionFieldHintType } from '@amdenterpriseai/types';

export type DropdownItemHint = {
  type: ActionFieldHintType;
  message: string;
};

export type DropdownActionItem = {
  key: string;
  className?: string;
  onPress: () => void;
  startContent?: ReactNode;
  /** Rendered after the label; a submenu parent shows its chevron instead. */
  endContent?: ReactNode;
  color?: string;
  label: string;
  hint?: DropdownItemHint[];
  isDisabled?: boolean;
  description?: string | ReactNode;
  /** Draws a separator after the item, or after the section it heads. */
  showDivider?: boolean;
  actions?: DropdownActionItem[];
  isSection?: boolean;
};
