// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import React from 'react';
import { render, screen } from '@testing-library/react';
import { ProgressCircle } from '@amdenterpriseai/components';

describe('ProgressCircle adapter', () => {
  it('exposes determinate progress to assistive tech', () => {
    render(<ProgressCircle aria-label="Uploading" value={60} />);
    expect(screen.getByRole('progressbar')).toHaveAttribute(
      'aria-valuenow',
      '60',
    );
  });

  it('omits the value while indeterminate', () => {
    render(<ProgressCircle aria-label="Uploading" isIndeterminate />);
    expect(screen.getByRole('progressbar')).not.toHaveAttribute(
      'aria-valuenow',
    );
  });

  it('renders content inside the circle', () => {
    render(
      <ProgressCircle aria-label="Uploading" value={60}>
        <span data-testid="icon" />
      </ProgressCircle>,
    );
    expect(screen.getByRole('progressbar')).toContainElement(
      screen.getByTestId('icon'),
    );
  });

  it('keeps content outside the svg so it does not spin', () => {
    render(
      <ProgressCircle aria-label="Uploading" isIndeterminate>
        <span data-testid="icon" />
      </ProgressCircle>,
    );
    expect(screen.getByTestId('icon').closest('svg')).toBeNull();
  });

  it('passes live values to a function child', () => {
    render(
      <ProgressCircle aria-label="Uploading" value={40}>
        {({ percentage, valueText }) => (
          <span>{`${percentage}|${valueText}`}</span>
        )}
      </ProgressCircle>,
    );
    expect(screen.getByText('40|40%')).toBeInTheDocument();
  });

  it('renders no content wrapper without children', () => {
    render(<ProgressCircle aria-label="Uploading" value={60} />);
    expect(
      screen.getByRole('progressbar').querySelector('[aria-hidden="true"]'),
    ).toBeNull();
  });

  it('maps size and color to HeroUI variant classes', () => {
    render(
      <ProgressCircle
        aria-label="Uploading"
        value={60}
        size="lg"
        color="success"
      />,
    );
    expect(screen.getByRole('progressbar')).toHaveClass(
      'progress-circle--lg',
      'progress-circle--success',
    );
  });

  it('keeps a custom className alongside the positioning class', () => {
    render(
      <ProgressCircle aria-label="Uploading" value={60} className="custom" />,
    );
    expect(screen.getByRole('progressbar')).toHaveClass('relative', 'custom');
  });
});
