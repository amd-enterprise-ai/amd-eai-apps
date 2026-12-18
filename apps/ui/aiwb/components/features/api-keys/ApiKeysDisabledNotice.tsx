// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { useTranslation } from 'next-i18next';

export default function ApiKeysDisabledNotice() {
  const { t } = useTranslation('api-keys');

  return (
    <div
      className="min-h-full flex flex-col w-full items-center justify-center"
      data-testid="api-keys-disabled-notice"
    >
      <p className="text-muted">{t('list.apiKeysDisabled')}</p>
    </div>
  );
}
