// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import type { Story, StoryDefault } from '@ladle/react';
import { IconCloudUpload } from '@tabler/icons-react';
import { ProgressCircle } from '../../../src/ProgressCircle';

export default { title: 'Components/ProgressCircle' } satisfies StoryDefault;

export const Default: Story = () => (
  <ProgressCircle aria-label="Loading" value={60} />
);

export const Sizes: Story = () => (
  <div className="flex items-center gap-6">
    <ProgressCircle aria-label="Loading" size="sm" value={40} />
    <ProgressCircle aria-label="Loading" size="md" value={60} />
    <ProgressCircle aria-label="Loading" size="lg" value={80} />
  </div>
);

export const Colors: Story = () => (
  <div className="flex items-center gap-6">
    <ProgressCircle aria-label="Default" color="default" value={60} />
    <ProgressCircle aria-label="Accent" color="accent" value={60} />
    <ProgressCircle aria-label="Success" color="success" value={60} />
    <ProgressCircle aria-label="Warning" color="warning" value={60} />
    <ProgressCircle aria-label="Danger" color="danger" value={60} />
  </div>
);

export const Indeterminate: Story = () => (
  <div className="flex items-center gap-6">
    <ProgressCircle aria-label="Loading" isIndeterminate />
    <ProgressCircle aria-label="Loading" isIndeterminate size="lg">
      <IconCloudUpload size={20} />
    </ProgressCircle>
  </div>
);

export const WithIcon: Story = () => (
  <div className="flex items-center gap-6">
    <ProgressCircle aria-label="Uploading" size="sm" value={40}>
      <IconCloudUpload size={12} />
    </ProgressCircle>
    <ProgressCircle aria-label="Uploading" size="md" value={60}>
      <IconCloudUpload size={16} />
    </ProgressCircle>
    <ProgressCircle aria-label="Uploading" size="lg" value={80}>
      <IconCloudUpload size={20} />
    </ProgressCircle>
  </div>
);

export const WithPercentage: Story = () => (
  <ProgressCircle aria-label="Uploading" size="lg" value={75}>
    {({ percentage }) => (
      <span className="text-[10px] font-medium">{Math.round(percentage)}</span>
    )}
  </ProgressCircle>
);
