// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import type { ReactNode } from 'react';

type DetailsFieldProps = {
  label: string;
  children: ReactNode;
  className?: string;
};

export const DetailsField = ({
  label,
  children,
  className = '',
}: DetailsFieldProps) => (
  <div className={className}>
    <p className="font-semibold text-foreground">{label}</p>
    <div>{children}</div>
  </div>
);
