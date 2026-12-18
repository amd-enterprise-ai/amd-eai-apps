// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { getPageTranslations as getBasePageTranslations } from '@amdenterpriseai/utils/server/i18n';

// The LoRA upload indicator, its cancel confirmation, and the upload
// notifications render in the app shell on every page, so the `loras`
// namespace must be serialized with every page — not only the LoRAs page.
// Without it, navigating away mid-upload shows raw translation keys.
const appShellNamespaces = ['loras'];

export function getPageTranslations(locale: string, namespaces: string[] = []) {
  return getBasePageTranslations(locale, [
    ...appShellNamespaces,
    ...namespaces,
  ]);
}
