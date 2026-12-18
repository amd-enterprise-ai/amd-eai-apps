// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { ProgressCircle as HeroUIProgressCircle, cn } from '@heroui/react';
import type { ComponentProps, ReactElement, ReactNode } from 'react';

type RootProps = ComponentProps<typeof HeroUIProgressCircle>;

type ProgressCircleRenderProps = Parameters<
  Extract<RootProps['children'], (...args: never[]) => unknown>
>[0];

export interface ProgressCircleProps extends Omit<RootProps, 'children'> {
  /**
   * Content centered inside the ring, typically an icon. The function form
   * receives the live `percentage` and `valueText`.
   */
  children?: ReactNode | ((values: ProgressCircleRenderProps) => ReactNode);
}

// The compound parts are fixed here so call sites only pass props. Content is
// a sibling of the svg rather than a child: HeroUI spins the svg while
// indeterminate, and the content must stay still.
const ProgressCircle = ({
  children,
  className,
  ...props
}: ProgressCircleProps): ReactElement => (
  <HeroUIProgressCircle {...props} className={cn('relative', className)}>
    {(values: ProgressCircleRenderProps) => (
      <>
        <HeroUIProgressCircle.Track>
          <HeroUIProgressCircle.TrackCircle />
          <HeroUIProgressCircle.FillCircle />
        </HeroUIProgressCircle.Track>
        {children != null && (
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 flex items-center justify-center"
          >
            {typeof children === 'function' ? children(values) : children}
          </div>
        )}
      </>
    )}
  </HeroUIProgressCircle>
);

export { ProgressCircle };
