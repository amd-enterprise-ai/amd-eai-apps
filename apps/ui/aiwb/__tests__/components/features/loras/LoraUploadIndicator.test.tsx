// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';

import { LoraUploadIndicator } from '@/components/features/loras/LoraUploadIndicator';
import type { LoraUploadJob } from '@/contexts/LoraUploadsContext';

const cancelUpload = vi.fn();
const retryCleanup = vi.fn();
let jobs: LoraUploadJob[] = [];

vi.mock('@/contexts/LoraUploadsContext', () => ({
  useLoraUploads: () => ({ jobs, cancelUpload, retryCleanup }),
}));

function job(overrides: Partial<LoraUploadJob> = {}): LoraUploadJob {
  return {
    id: 'adapter-1',
    project: 'project1',
    displayName: 'My Adapter',
    status: 'uploading',
    progress: { bytesUploaded: 50, bytesTotal: 100 },
    createdAt: '2024-01-01T00:00:00.000Z',
    ...overrides,
  };
}

const openList = () =>
  fireEvent.click(screen.getByTestId('lora-upload-trigger'));

describe('LoraUploadIndicator', () => {
  beforeEach(() => {
    jobs = [];
  });

  it('renders nothing when there are no uploads', () => {
    const { container } = render(<LoraUploadIndicator />);
    expect(container).toBeEmptyDOMElement();
  });

  it('keeps the upload list closed until the toolbar button is pressed', () => {
    jobs = [job()];
    render(<LoraUploadIndicator />);

    expect(screen.getByTestId('lora-upload-trigger')).toBeInTheDocument();
    expect(screen.queryByText('My Adapter')).not.toBeInTheDocument();

    openList();

    expect(screen.getByText('My Adapter')).toBeInTheDocument();
  });

  it('shows an active upload with its progress and a cancel action', () => {
    jobs = [job()];
    render(<LoraUploadIndicator />);

    openList();

    expect(screen.getByTestId('lora-upload-chip')).toHaveTextContent(
      'My Adapter',
    );
    expect(screen.getByText('onboard.upload.progress')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'onboard.upload.cancel.action' }),
    ).toBeInTheDocument();
  });

  it('exposes the overall upload progress as a labelled progress bar', () => {
    jobs = [job({ progress: { bytesUploaded: 25, bytesTotal: 100 } })];
    render(<LoraUploadIndicator />);

    const progress = screen.getByRole('progressbar', {
      name: 'onboard.upload.overallProgressLabel',
    });

    expect(progress).toHaveAttribute('aria-valuemin', '0');
    expect(progress).toHaveAttribute('aria-valuemax', '100');
    expect(progress).toHaveAttribute('aria-valuenow', '25');
  });

  describe('trigger ring', () => {
    const progress = (bytesUploaded: number, bytesTotal: number) => ({
      bytesUploaded,
      bytesTotal,
    });
    const ring = () =>
      screen.getByRole('progressbar', {
        name: 'onboard.upload.overallProgressLabel',
      });

    it('weights overall progress by bytes rather than averaging the uploads', () => {
      jobs = [
        job({ id: 'small', progress: progress(100, 100) }),
        job({ id: 'large', progress: progress(0, 900) }),
      ];
      render(<LoraUploadIndicator />);

      // 100 of 1000 bytes; a plain average of the two percentages would read 50.
      expect(ring()).toHaveAttribute('aria-valuenow', '10');
      expect(ring()).toHaveClass('progress-circle--accent');
    });

    it('leaves an upload that is being cancelled out of the overall progress', () => {
      jobs = [
        job({ id: 'live', progress: progress(50, 100) }),
        job({ id: 'going', status: 'cancelling', progress: progress(0, 1000) }),
      ];
      render(<LoraUploadIndicator />);

      expect(ring()).toHaveAttribute('aria-valuenow', '50');
      expect(ring()).toHaveClass('progress-circle--accent');
    });

    it('leaves an upload whose cleanup failed out of the overall progress', () => {
      jobs = [
        job({ id: 'live', progress: progress(50, 100) }),
        job({
          id: 'stale',
          status: 'cancellationFailed',
          progress: progress(0, 1000),
        }),
      ];
      render(<LoraUploadIndicator />);

      expect(ring()).toHaveAttribute('aria-valuenow', '50');
    });

    it('turns red and spins when every remaining upload is being cancelled', () => {
      jobs = [job({ status: 'cancelling' })];
      render(<LoraUploadIndicator />);

      expect(ring()).toHaveClass('progress-circle--danger');
      expect(ring()).not.toHaveAttribute('aria-valuenow');
    });

    it('stays red while a cancellation is the only thing left even next to a failed cleanup', () => {
      jobs = [
        job({ id: 'going', status: 'cancelling' }),
        job({ id: 'stale', status: 'cancellationFailed' }),
      ];
      render(<LoraUploadIndicator />);

      expect(ring()).toHaveClass('progress-circle--danger');
    });

    it('spins while an upload is still being created and nothing is transferring yet', () => {
      jobs = [job({ status: 'creating', progress: progress(0, 100) })];
      render(<LoraUploadIndicator />);

      expect(ring()).not.toHaveAttribute('aria-valuenow');
      expect(ring()).toHaveClass('progress-circle--accent');
    });

    it('shows a determinate ring as soon as one upload is transferring', () => {
      jobs = [
        job({
          id: 'preparing',
          status: 'creating',
          progress: progress(0, 100),
        }),
        job({ id: 'sending', progress: progress(25, 100) }),
      ];
      render(<LoraUploadIndicator />);

      expect(ring()).toHaveAttribute('aria-valuenow', '12.5');
    });

    it('is empty and calm when only failed cleanups remain', () => {
      jobs = [job({ status: 'cancellationFailed' })];
      render(<LoraUploadIndicator />);

      expect(ring()).toHaveAttribute('aria-valuenow', '0');
      expect(ring()).toHaveClass('progress-circle--accent');
    });
  });

  it('confirms cancellation through the shared modal before cancelling', () => {
    jobs = [job()];
    render(<LoraUploadIndicator />);
    openList();

    fireEvent.click(
      screen.getByRole('button', { name: 'onboard.upload.cancel.action' }),
    );
    expect(screen.getByTestId('confirmation-modal')).toBeInTheDocument();
    expect(cancelUpload).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('confirm-button'));
    expect(cancelUpload).toHaveBeenCalledWith('adapter-1');
  });

  it('does not cancel when the confirmation is dismissed', () => {
    jobs = [job()];
    render(<LoraUploadIndicator />);
    openList();

    fireEvent.click(
      screen.getByRole('button', { name: 'onboard.upload.cancel.action' }),
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'actions.close.title' }),
    );

    expect(cancelUpload).not.toHaveBeenCalled();
    expect(screen.queryByTestId('confirmation-modal')).not.toBeInTheDocument();
  });

  it('offers a direct retry action for a cancellation that failed, with no confirmation', () => {
    jobs = [job({ status: 'cancellationFailed' })];
    render(<LoraUploadIndicator />);
    openList();

    expect(
      screen.getByText('onboard.upload.status.cancellationFailed'),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole('button', {
        name: 'onboard.upload.actions.retryCleanup',
      }),
    );

    expect(retryCleanup).toHaveBeenCalledWith('adapter-1');
    expect(screen.queryByTestId('confirmation-modal')).not.toBeInTheDocument();
  });

  it('says a failed upload could not be cleaned up, rather than that a cancellation failed', () => {
    jobs = [job({ status: 'cleanupFailed' })];
    render(<LoraUploadIndicator />);
    openList();

    expect(
      screen.getByText('onboard.upload.status.cleanupFailed'),
    ).toBeInTheDocument();
    expect(
      screen.queryByText('onboard.upload.status.cancellationFailed'),
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole('button', {
        name: 'onboard.upload.actions.retryCleanup',
      }),
    );

    expect(retryCleanup).toHaveBeenCalledWith('adapter-1');
  });

  it('hides the cancel action while a cancellation is already in progress', () => {
    jobs = [job({ status: 'cancelling' })];
    render(<LoraUploadIndicator />);
    openList();

    expect(
      screen.getByText('onboard.upload.status.cancelling'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'onboard.upload.cancel.action' }),
    ).not.toBeInTheDocument();
  });
});
