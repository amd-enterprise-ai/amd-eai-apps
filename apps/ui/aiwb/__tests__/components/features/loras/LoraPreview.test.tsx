// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { LoraPreview } from '@/components/features/loras/LoraPreview';
import type {
  LoraFolderManifestMetadata,
  LoraFolderPeftMetadata,
} from '@/lib/app/loraFolder';

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  Card: ({ children, ...props }: { children: ReactNode }) => (
    <div {...props}>{children}</div>
  ),
  CardBody: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  NoDataDisplay: () => <span>not set</span>,
  cn: (...classes: (string | false | null | undefined)[]) =>
    classes.filter(Boolean).join(' '),
  Tooltip: ({ children }: { children: ReactNode }) => children,
}));

const manifestMetadata: LoraFolderManifestMetadata = {
  source: 'manifest',
  folderName: 'my-lora',
  modelId: 'example-org/my-adapter',
  displayName: 'My Adapter',
  description: 'A test adapter',
  compatibleWith: ['example-org/example-model'],
  rank: 16,
  hyperparameters: { rank: 16, alpha: 32, dropout: 0.1 },
  trainingSettings: { batchSize: null, epochs: null, learningRate: null },
  fileCount: 2,
  totalSizeBytes: 1024,
  files: [],
};

const peftMetadata: LoraFolderPeftMetadata = {
  source: 'peft',
  folderName: 'my-lora',
  baseModelNameOrPath: 'example-org/example-model',
  hyperparameters: { rank: 16, alpha: 32, dropout: 0.1 },
  fileCount: 2,
  totalSizeBytes: 1024,
  files: [],
};

describe('LoraPreview', () => {
  describe('for a folder with a manifest', () => {
    it('shows the display name in the foreground colour with its description, base model and rank in the card', () => {
      render(<LoraPreview metadata={manifestMetadata} />);

      const card = within(screen.getByTestId('onboard-lora-preview-card'));
      expect(card.getByText('My Adapter')).toHaveClass('text-foreground');
      expect(card.getByText('A test adapter')).toBeInTheDocument();
      expect(card.getByText('example-org/example-model')).toBeInTheDocument();
      expect(card.getByText('16')).toBeInTheDocument();
    });

    it('lays alpha and dropout out in two columns', () => {
      render(<LoraPreview metadata={manifestMetadata} />);

      const row = screen.getByText('onboard.fields.alpha').closest('.grid');
      expect(row).toHaveClass('grid-cols-2');
      expect(row).not.toHaveClass('grid-cols-3');
    });

    it('shows the adapter ID, alpha and dropout below the card without repeating the rank or the folder size', () => {
      render(<LoraPreview metadata={manifestMetadata} />);

      const preview = within(screen.getByTestId('onboard-lora-preview'));
      expect(preview.getByText('example-org/my-adapter')).toBeVisible();
      expect(preview.getByText('32')).toBeInTheDocument();
      expect(preview.getByText('0.1')).toBeInTheDocument();
      expect(
        preview.queryByText('onboard.fields.rank'),
      ).not.toBeInTheDocument();
      expect(
        preview.queryByText('onboard.fields.fileCount'),
      ).not.toBeInTheDocument();
      expect(
        preview.queryByText('onboard.fields.totalSize'),
      ).not.toBeInTheDocument();
    });

    it('falls back to a no-data placeholder when the manifest has no display name', () => {
      render(
        <LoraPreview
          metadata={{
            ...manifestMetadata,
            displayName: null,
            description: null,
          }}
        />,
      );

      const card = within(screen.getByTestId('onboard-lora-preview-card'));
      expect(card.getByText('not set')).toBeInTheDocument();
      expect(card.queryByText('A test adapter')).not.toBeInTheDocument();
    });
  });

  describe('for a folder described only by its PEFT config', () => {
    it('hides the card and the adapter ID', () => {
      render(<LoraPreview metadata={peftMetadata} />);

      expect(
        screen.queryByTestId('onboard-lora-preview-card'),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText('onboard.fields.adapterId'),
      ).not.toBeInTheDocument();
    });

    it('lays rank, alpha and dropout out in three columns', () => {
      render(<LoraPreview metadata={peftMetadata} />);

      const row = screen.getByText('onboard.fields.rank').closest('.grid');
      expect(row).toHaveClass('grid-cols-3');
      expect(row).not.toHaveClass('grid-cols-2');
    });

    it('shows rank, alpha and dropout', () => {
      render(<LoraPreview metadata={peftMetadata} />);

      const preview = within(screen.getByTestId('onboard-lora-preview'));
      expect(preview.getByText('onboard.fields.rank')).toBeInTheDocument();
      expect(preview.getByText('16')).toBeInTheDocument();
      expect(preview.getByText('32')).toBeInTheDocument();
      expect(preview.getByText('0.1')).toBeInTheDocument();
    });

    it('shows a no-data placeholder for values the config does not provide', () => {
      render(
        <LoraPreview
          metadata={{
            ...peftMetadata,
            hyperparameters: { rank: 16, alpha: 32, dropout: null },
          }}
        />,
      );

      expect(screen.getByText('not set')).toBeInTheDocument();
    });
  });
});
