// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';

import type { OnboardLoraSubmission } from '@/components/features/loras/OnboardLoraModal';
import {
  LoraUploadsProvider,
  useLoraUploads,
} from '@/contexts/LoraUploadsContext';
import {
  LoraUploadCancelledError,
  type LoraUploadOutcome,
  LoraUploadTransferError,
} from '@/lib/app/loraUploadManager';

const mockToast = { success: vi.fn(), error: vi.fn(), warning: vi.fn() };

vi.mock('@amdenterpriseai/hooks', () => ({
  useSystemToast: () => ({ toast: mockToast }),
}));
vi.mock('@/lib/app/loraUploadManager', async () => {
  const actual = await vi.importActual<
    typeof import('@/lib/app/loraUploadManager')
  >('@/lib/app/loraUploadManager');
  return {
    ...actual,
    startLoraUpload: vi.fn(),
    cleanUpLoraUpload: vi.fn(),
  };
});

import * as loraUploadManager from '@/lib/app/loraUploadManager';

const mockedManager = vi.mocked(loraUploadManager);

function submission(): OnboardLoraSubmission {
  return {
    files: [
      {
        relativePath: 'my-lora/adapter_config.json',
        file: new File(['{}'], 'adapter_config.json'),
      },
    ],
    folderName: 'my-lora',
    totalSizeBytes: 2,
    createRequest: {
      type: 'adapter',
      source: { type: 'upload' },
      modelId: 'example-org/my-adapter',
      compatibleWith: ['example-org/example-model'],
      rank: 16,
      displayName: 'My Adapter',
      description: null,
      hyperparameters: {
        batchSize: null,
        epochs: null,
        learningRate: null,
        lora: { rank: 16, alpha: 32, dropout: 0.1 },
      },
      files: ['adapter_config.json'],
    },
  };
}

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>
      <LoraUploadsProvider>{children}</LoraUploadsProvider>
    </QueryClientProvider>
  );
  return { wrapper, invalidateSpy };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('LoraUploadsProvider', () => {
  it('tracks a successful upload from creating through to completion', async () => {
    let resolveCompletion: (outcome: LoraUploadOutcome) => void = () => {};
    const completion = new Promise<LoraUploadOutcome>((resolve) => {
      resolveCompletion = resolve;
    });
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-xyz',
      completion,
    });
    const { wrapper, invalidateSpy } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });

    expect(result.current.jobs).toHaveLength(1);
    expect(result.current.jobs[0].status).toBe('creating');

    await waitFor(() =>
      expect(result.current.jobs[0].status).toBe('uploading'),
    );
    expect(result.current.jobs[0].artifactName).toBe('adapter-xyz');

    await act(async () => {
      resolveCompletion({ status: 'completed' });
      await completion;
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['project', 'project1', 'artifacts'],
    });
    // The t() mock ignores keyPrefix/interpolation and echoes the leaf key.
    expect(mockToast.success).toHaveBeenCalledWith('success');
  });

  it('removes the job and shows an error toast when the upload fails terminally', async () => {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-fail',
      completion: Promise.resolve({
        status: 'failed',
        error: new Error('object storage is unreachable'),
      }),
    });
    const { wrapper, invalidateSpy } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });

    // The manager's own cleanup already removed the artifact by the time this
    // settles, so the row disappears immediately rather than lingering as "failed".
    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['project', 'project1', 'artifacts'],
    });
    expect(mockToast.error).toHaveBeenCalledWith('failed');
  });

  it('cancelling an upload aborts its signal and marks it cancelled', async () => {
    let capturedSignal: AbortSignal | undefined;
    let resolveCompletion: (outcome: LoraUploadOutcome) => void = () => {};
    mockedManager.startLoraUpload.mockImplementation(
      async (_project, _submission, options) => {
        capturedSignal = options.signal;
        return {
          artifactName: 'adapter-cancel',
          completion: new Promise<LoraUploadOutcome>((resolve) => {
            resolveCompletion = resolve;
          }),
        };
      },
    );
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );

    act(() => {
      result.current.cancelUpload(result.current.jobs[0].id);
    });

    expect(capturedSignal?.aborted).toBe(true);
    expect(result.current.jobs[0].status).toBe('cancelling');

    await act(async () => {
      resolveCompletion({ status: 'cancelled' });
    });

    // Cleanup already deleted the artifact, so the row is removed right away rather
    // than lingering with a "cancelled" status (matching scenario 6).
    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
  });

  it('marks a job cancellationFailed when cleanup fails, and clears it once a retry succeeds', async () => {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-cleanup-fails',
      completion: Promise.resolve({
        status: 'cleanupFailed',
        after: 'cancel',
        uploadError: new Error('upload broke'),
        cleanupError: new Error('object storage unreachable'),
      }),
    });
    mockedManager.cleanUpLoraUpload.mockResolvedValueOnce(undefined);
    const { wrapper, invalidateSpy } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });

    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('cancellationFailed'),
    );

    act(() => {
      result.current.retryCleanup(result.current.jobs[0].id);
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(mockedManager.cleanUpLoraUpload).toHaveBeenCalledWith(
      'project1',
      'adapter-cleanup-fails',
    );
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['project', 'project1', 'artifacts'],
    });
  });

  it('keeps a job cancellationFailed when the cleanup retry itself fails', async () => {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-cleanup-fails',
      completion: Promise.resolve({
        status: 'cleanupFailed',
        after: 'cancel',
        uploadError: new Error('upload broke'),
        cleanupError: new Error('object storage unreachable'),
      }),
    });
    mockedManager.cleanUpLoraUpload.mockRejectedValueOnce(
      new Error('still unreachable'),
    );
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('cancellationFailed'),
    );

    act(() => {
      result.current.retryCleanup(result.current.jobs[0].id);
    });

    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('cancellationFailed'),
    );
    expect(mockToast.error).toHaveBeenCalledWith('retryCancellationFailed');
  });

  it('keeps a job cancelling when the cancel arrives before the artifact exists', async () => {
    let resolveHandle: (handle: {
      artifactName: string;
      completion: Promise<LoraUploadOutcome>;
    }) => void = () => {};
    let resolveCompletion: (outcome: LoraUploadOutcome) => void = () => {};
    mockedManager.startLoraUpload.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveHandle = resolve;
        }),
    );
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });
    expect(result.current.jobs[0].status).toBe('creating');
    act(() => {
      result.current.cancelUpload(result.current.jobs[0].id);
    });
    expect(result.current.jobs[0].status).toBe('cancelling');

    await act(async () => {
      resolveHandle({
        artifactName: 'adapter-late',
        completion: new Promise<LoraUploadOutcome>((resolve) => {
          resolveCompletion = resolve;
        }),
      });
    });

    expect(result.current.jobs[0]).toMatchObject({
      artifactName: 'adapter-late',
      status: 'cancelling',
    });

    await act(async () => {
      resolveCompletion({ status: 'cancelled' });
    });
    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
  });

  it('keeps the job id stable when creation resolves so a cancel requested while creating still lands', async () => {
    let capturedSignal: AbortSignal | undefined;
    let resolveHandle: (handle: {
      artifactName: string;
      completion: Promise<LoraUploadOutcome>;
    }) => void = () => {};
    let resolveCompletion: (outcome: LoraUploadOutcome) => void = () => {};
    mockedManager.startLoraUpload.mockImplementation(
      (_project, _submission, options) => {
        capturedSignal = options.signal;
        return new Promise((resolve) => {
          resolveHandle = resolve;
        });
      },
    );
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });
    act(() => {
      result.current.startUpload('project1', submission());
    });
    const idWhileCreating = result.current.jobs[0].id;
    expect(result.current.jobs[0].artifactName).toBeUndefined();

    await act(async () => {
      resolveHandle({
        artifactName: 'adapter-created',
        completion: new Promise<LoraUploadOutcome>((resolve) => {
          resolveCompletion = resolve;
        }),
      });
    });

    expect(result.current.jobs[0]).toMatchObject({
      id: idWhileCreating,
      artifactName: 'adapter-created',
      status: 'uploading',
    });
    act(() => {
      result.current.cancelUpload(idWhileCreating);
    });
    expect(capturedSignal?.aborted).toBe(true);
    expect(result.current.jobs[0].status).toBe('cancelling');
    await act(async () => {
      resolveCompletion({ status: 'cancelled' });
    });
    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
  });

  it('applies progress updates to the job that was started while creating', async () => {
    let reportProgress: (progress: {
      bytesUploaded: number;
      bytesTotal: number;
    }) => void = () => {};
    mockedManager.startLoraUpload.mockImplementation(
      async (_project, _submission, options) => {
        reportProgress = options.onProgress ?? (() => {});
        return {
          artifactName: 'adapter-progress-id',
          completion: new Promise<LoraUploadOutcome>(() => {}),
        };
      },
    );
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });
    act(() => {
      result.current.startUpload('project1', submission());
    });
    const id = result.current.jobs[0].id;
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );

    act(() => reportProgress({ bytesUploaded: 100, bytesTotal: 100 }));

    expect(result.current.jobs[0]).toMatchObject({
      id,
      progress: { bytesUploaded: 100, bytesTotal: 100 },
    });
  });

  it('retries cleanup against the artifact name rather than the client job id', async () => {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-cleanup-name',
      completion: Promise.resolve({
        status: 'cleanupFailed',
        after: 'failure',
        uploadError: new Error('upload broke'),
        cleanupError: new Error('object storage unreachable'),
      }),
    });
    mockedManager.cleanUpLoraUpload.mockResolvedValueOnce(undefined);
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });
    act(() => {
      result.current.startUpload('project1', submission());
    });
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('cleanupFailed'),
    );
    expect(result.current.jobs[0].id).not.toBe('adapter-cleanup-name');

    act(() => {
      result.current.retryCleanup(result.current.jobs[0].id);
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(mockedManager.cleanUpLoraUpload).toHaveBeenCalledWith(
      'project1',
      'adapter-cleanup-name',
    );
  });

  it('falls back to the folder name when the display name is empty', () => {
    mockedManager.startLoraUpload.mockReturnValue(new Promise(() => {}));
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });
    const emptyNamed = submission();
    emptyNamed.createRequest.displayName = '';

    act(() => {
      result.current.startUpload('project1', emptyNamed);
    });

    expect(result.current.jobs[0].displayName).toBe('my-lora');
  });

  it('does not toast when an upload is cancelled', async () => {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-cancelled',
      completion: Promise.resolve({ status: 'cancelled' }),
    });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(mockToast.error).not.toHaveBeenCalled();
    expect(mockToast.success).not.toHaveBeenCalled();
  });

  it('keeps the uploaded adapter and says it is not ready yet, rather than reporting a failure', async () => {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-slow',
      completion: Promise.resolve({ status: 'notReady' }),
    });
    const { wrapper, invalidateSpy } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(mockToast.warning).toHaveBeenCalledWith('notReady');
    expect(mockToast.error).not.toHaveBeenCalled();
    expect(mockToast.success).not.toHaveBeenCalled();
    expect(mockedManager.cleanUpLoraUpload).not.toHaveBeenCalled();
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ['project', 'project1', 'artifacts'],
    });
  });

  it('reports a failure to create the artifact, with nothing to clean up', async () => {
    mockedManager.startLoraUpload.mockRejectedValue(
      new Error('quota exceeded'),
    );
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(mockToast.error).toHaveBeenCalledWith('failed');
    expect(mockedManager.cleanUpLoraUpload).not.toHaveBeenCalled();
  });

  it('throttles progress updates but always applies the final one', async () => {
    let reportProgress: (progress: {
      bytesUploaded: number;
      bytesTotal: number;
    }) => void = () => {};
    mockedManager.startLoraUpload.mockImplementation(
      async (_project, _submission, options) => {
        reportProgress = options.onProgress ?? (() => {});
        return {
          artifactName: 'adapter-progress',
          completion: new Promise<LoraUploadOutcome>(() => {}),
        };
      },
    );
    const now = vi.spyOn(Date, 'now');
    now.mockReturnValue(1_000_000);
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });

    act(() => {
      result.current.startUpload('project1', submission());
    });
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );

    act(() => reportProgress({ bytesUploaded: 10, bytesTotal: 100 }));
    expect(result.current.jobs[0].progress.bytesUploaded).toBe(10);

    now.mockReturnValue(1_000_050);
    act(() => reportProgress({ bytesUploaded: 20, bytesTotal: 100 }));
    expect(result.current.jobs[0].progress.bytesUploaded).toBe(10);

    now.mockReturnValue(1_000_300);
    act(() => reportProgress({ bytesUploaded: 30, bytesTotal: 100 }));
    expect(result.current.jobs[0].progress.bytesUploaded).toBe(30);

    now.mockReturnValue(1_000_310);
    act(() => reportProgress({ bytesUploaded: 100, bytesTotal: 100 }));
    expect(result.current.jobs[0].progress.bytesUploaded).toBe(100);
  });
});

describe('LoraUploadsProvider cleanup failure reporting', () => {
  async function failCleanupAfter(
    after: 'cancel' | 'failure',
    uploadError: unknown,
  ) {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-cleanup-fails',
      completion: Promise.resolve({
        status: 'cleanupFailed',
        after,
        uploadError,
        cleanupError: new Error('object storage unreachable'),
      }),
    });
    const { wrapper } = createWrapper();
    const { result } = renderHook(() => useLoraUploads(), { wrapper });
    act(() => {
      result.current.startUpload('project1', submission());
    });
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe(
        after === 'cancel' ? 'cancellationFailed' : 'cleanupFailed',
      ),
    );
    return result;
  }

  it('tells the user what stopped the upload as well as that cleanup failed', async () => {
    await failCleanupAfter(
      'failure',
      new LoraUploadTransferError('Upload failed', 'status', 400),
    );

    expect(mockToast.error).toHaveBeenCalledWith('uploadAndCleanupFailed');
  });

  it("retries a failed upload's cleanup without calling it a cancellation", async () => {
    const result = await failCleanupAfter(
      'failure',
      new LoraUploadTransferError('Upload failed', 'status', 400),
    );
    mockedManager.cleanUpLoraUpload.mockRejectedValueOnce(
      new Error('still unreachable'),
    );

    act(() => {
      result.current.retryCleanup(result.current.jobs[0].id);
    });

    await waitFor(() =>
      expect(mockToast.error).toHaveBeenCalledWith('retryCleanupFailed'),
    );
    expect(result.current.jobs[0].status).toBe('cleanupFailed');
    expect(mockToast.error).not.toHaveBeenCalledWith('retryCancellationFailed');
  });

  it('reports only the failed cleanup when the user is the one who cancelled', async () => {
    await failCleanupAfter('cancel', new LoraUploadCancelledError());

    expect(mockToast.error).toHaveBeenCalledWith('cancellationFailed');
  });
});

describe('LoraUploadsProvider page-leave protection', () => {
  const request = vi.fn();
  let sentinel: { released: boolean; release: ReturnType<typeof vi.fn> };
  let finishUpload: (outcome: LoraUploadOutcome) => void;

  function startRunningUpload() {
    mockedManager.startLoraUpload.mockResolvedValue({
      artifactName: 'adapter-running',
      completion: new Promise<LoraUploadOutcome>((resolve) => {
        finishUpload = resolve;
      }),
    });
    const { wrapper } = createWrapper();
    const rendered = renderHook(() => useLoraUploads(), { wrapper });
    act(() => {
      rendered.result.current.startUpload('project1', submission());
    });
    return rendered;
  }

  function setVisibility(state: 'visible' | 'hidden') {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      value: state,
    });
    document.dispatchEvent(new Event('visibilitychange'));
  }

  function attemptToLeave(): boolean {
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  }

  beforeEach(() => {
    sentinel = {
      released: false,
      release: vi.fn(async () => {
        sentinel.released = true;
      }),
    };
    request.mockReset();
    request.mockResolvedValue(sentinel);
    Object.defineProperty(navigator, 'wakeLock', {
      configurable: true,
      value: { request },
    });
  });

  afterEach(() => {
    setVisibility('visible');
    Reflect.deleteProperty(navigator, 'wakeLock');
  });

  it('asks the browser to confirm leaving only while an upload is running', async () => {
    const { result } = startRunningUpload();
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );

    expect(attemptToLeave()).toBe(true);

    await act(async () => {
      finishUpload({ status: 'completed' });
    });
    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    expect(attemptToLeave()).toBe(false);
  });

  it('does not interfere with leaving when nothing is uploading', () => {
    const { wrapper } = createWrapper();
    renderHook(() => useLoraUploads(), { wrapper });

    expect(attemptToLeave()).toBe(false);
    expect(request).not.toHaveBeenCalled();
  });

  it('keeps the screen awake while uploading and lets go when uploads end', async () => {
    const { result } = startRunningUpload();
    await waitFor(() => expect(request).toHaveBeenCalledWith('screen'));
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );
    expect(sentinel.release).not.toHaveBeenCalled();

    await act(async () => {
      finishUpload({ status: 'completed' });
    });

    await waitFor(() => expect(result.current.jobs).toHaveLength(0));
    await waitFor(() => expect(sentinel.release).toHaveBeenCalled());
  });

  it('asks for the screen lock again when the user returns to the tab', async () => {
    const { result } = startRunningUpload();
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );

    // The browser drops the lock itself when the tab is hidden.
    setVisibility('hidden');
    sentinel.released = true;
    expect(request).toHaveBeenCalledTimes(1);

    setVisibility('visible');

    await waitFor(() => expect(request).toHaveBeenCalledTimes(2));
  });

  it('does not ask again on a visibility change while the lock is still held', async () => {
    const { result } = startRunningUpload();
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(result.current.jobs[0]?.status).toBe('uploading'),
    );

    setVisibility('visible');

    expect(request).toHaveBeenCalledTimes(1);
  });
});
