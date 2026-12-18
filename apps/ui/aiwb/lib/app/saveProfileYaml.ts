// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import type { components } from '@/types/api';

/** Hands an exported profile document to the browser as a `<profile-name>.yaml` download. */
export const saveProfileYaml = ({
  profileName,
  content,
}: components['schemas']['InferenceProfileExportResponse']): void => {
  const url = URL.createObjectURL(
    new Blob([content], { type: 'application/yaml' }),
  );
  const link = document.createElement('a');
  link.href = url;
  link.download = `${profileName}.yaml`;
  link.click();
  URL.revokeObjectURL(url);
};
