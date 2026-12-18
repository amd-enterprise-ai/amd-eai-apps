// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { LoraMetadataLine } from '@/components/features/loras/LoraMetadataLine';

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      key === 'list.compatibleWithMoreCount' ? `+${options?.count} more` : key,
  }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  Tooltip: ({
    children,
    content,
  }: {
    children: ReactNode;
    content: ReactNode;
  }) => (
    <div>
      {children}
      <div data-testid="tooltip-content">{content}</div>
    </div>
  ),
}));

describe('LoraMetadataLine', () => {
  it('shows the base model without a separator when there is no rank', () => {
    render(<LoraMetadataLine compatibleWith={['org/base']} rank={null} />);

    expect(screen.getByText('org/base')).toBeInTheDocument();
    expect(screen.queryByText('•')).not.toBeInTheDocument();
  });

  it('shows the rank without a separator when there is no base model', () => {
    render(<LoraMetadataLine compatibleWith={[]} rank={8} />);

    expect(screen.getByText('8')).toBeInTheDocument();
    expect(screen.queryByText('•')).not.toBeInTheDocument();
  });

  it('separates the base model and rank', () => {
    render(<LoraMetadataLine compatibleWith={['org/base']} rank={8} />);

    expect(screen.getByText('org/base')).toBeInTheDocument();
    expect(screen.getByText('8')).toBeInTheDocument();
    expect(screen.getByText('•')).toBeInTheDocument();
  });

  it('summarises additional base models and lists them in the tooltip', () => {
    render(
      <LoraMetadataLine
        compatibleWith={['org/base', 'org/other-a', 'org/other-b']}
        rank={null}
      />,
    );

    expect(screen.getByText('+2 more')).toBeInTheDocument();
    expect(screen.getByTestId('tooltip-content')).toHaveTextContent(
      'org/other-aorg/other-b',
    );
  });

  it('renders nothing without a base model or rank', () => {
    const { container } = render(
      <LoraMetadataLine compatibleWith={[]} rank={null} />,
    );

    expect(container).toBeEmptyDOMElement();
  });
});
