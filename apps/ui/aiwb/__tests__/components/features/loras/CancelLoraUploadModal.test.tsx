// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { fireEvent, render, screen } from '@testing-library/react';

import { CancelLoraUploadModal } from '@/components/features/loras/CancelLoraUploadModal';
import type { LoraUploadJob } from '@/contexts/LoraUploadsContext';

const cancelUpload = vi.fn();
let jobs: LoraUploadJob[] = [];

vi.mock('@/contexts/LoraUploadsContext', () => ({
  useLoraUploads: () => ({ jobs, cancelUpload }),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ConfirmationModal: ({
    description,
    onConfirm,
  }: {
    description: string;
    onConfirm: () => void;
  }) => (
    <div data-testid="confirmation-modal">
      <span>{description}</span>
      <button data-testid="confirm-button" onClick={onConfirm} />
    </div>
  ),
}));

function job(overrides: Partial<LoraUploadJob> = {}): LoraUploadJob {
  return {
    id: 'upload-1',
    project: 'project1',
    displayName: 'My Adapter',
    status: 'uploading',
    progress: { bytesUploaded: 50, bytesTotal: 100 },
    createdAt: '2024-01-01T00:00:00.000Z',
    ...overrides,
  };
}

describe('CancelLoraUploadModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    jobs = [];
  });

  it('renders nothing when no job is awaiting confirmation', () => {
    jobs = [job()];
    render(<CancelLoraUploadModal jobId={undefined} onClose={vi.fn()} />);

    expect(screen.queryByTestId('confirmation-modal')).not.toBeInTheDocument();
  });

  it('renders nothing when the job no longer exists', () => {
    render(<CancelLoraUploadModal jobId="gone" onClose={vi.fn()} />);

    expect(screen.queryByTestId('confirmation-modal')).not.toBeInTheDocument();
  });

  it('still asks for confirmation when the job has an empty display name', () => {
    jobs = [job({ displayName: '' })];
    render(<CancelLoraUploadModal jobId="upload-1" onClose={vi.fn()} />);

    expect(screen.getByTestId('confirmation-modal')).toBeInTheDocument();
  });

  it('cancels the job and closes when confirmed', () => {
    jobs = [job()];
    const onClose = vi.fn();
    render(<CancelLoraUploadModal jobId="upload-1" onClose={onClose} />);

    fireEvent.click(screen.getByTestId('confirm-button'));

    expect(cancelUpload).toHaveBeenCalledWith('upload-1');
    expect(onClose).toHaveBeenCalled();
  });

  it('keeps the confirmation open when the job gains an artifact name', () => {
    jobs = [job({ status: 'creating' })];
    const { rerender } = render(
      <CancelLoraUploadModal jobId="upload-1" onClose={vi.fn()} />,
    );

    jobs = [job({ status: 'uploading', artifactName: 'adapter-created' })];
    rerender(<CancelLoraUploadModal jobId="upload-1" onClose={vi.fn()} />);
    fireEvent.click(screen.getByTestId('confirm-button'));

    expect(cancelUpload).toHaveBeenCalledWith('upload-1');
  });
});
