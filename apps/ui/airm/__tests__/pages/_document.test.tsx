// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import type React from 'react';

import Document from '@/pages/_document';

vi.mock('next/document', () => ({
  Html: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  Head: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  Main: () => <main data-testid="main" />,
  NextScript: () => <script data-testid="next-script" />,
}));

describe('Custom document', () => {
  it('renders mobile web app metadata and core next placeholders', () => {
    render(<Document />);

    expect(screen.getByTestId('main')).toBeInTheDocument();
    expect(screen.getByTestId('next-script')).toBeInTheDocument();
    expect(
      document.querySelector('meta[name="mobile-web-app-capable"]'),
    ).toHaveAttribute('content', 'yes');
    expect(
      document.querySelector('meta[name="mobile-web-app-title"]'),
    ).toHaveAttribute('content', 'AMD Enterprise AI');
  });
});
