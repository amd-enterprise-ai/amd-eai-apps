// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import type { LoraUploadJobStatus } from '@/contexts/LoraUploadsContext';

/**
 * Whether deleting the job's artifact failed, leaving a row that offers a retry instead of a
 * cancel. Kept outside the context so components can ask without depending on its provider.
 */
export const isCleanupFailed = (status: LoraUploadJobStatus): boolean =>
  status === 'cancellationFailed' || status === 'cleanupFailed';
