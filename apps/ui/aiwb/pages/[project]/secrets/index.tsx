// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import React from 'react';

import { WorkbenchSecretsPageContent } from '@/components/features/secrets/WorkbenchSecretsPageContent';
import { getPageTranslations } from '@/lib/server/i18n';

const WorkbenchSecretsPage: React.FC = () => {
  return <WorkbenchSecretsPageContent />;
};

export default WorkbenchSecretsPage;

export async function getServerSideProps(context: any) {
  const { locale } = context;

  return {
    props: {
      ...(await getPageTranslations(locale, ['secrets'])),
    },
  };
}
