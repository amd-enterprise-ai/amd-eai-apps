// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import type { Workload } from '@/types/workloads';
import type { WorkspaceCatalogItem } from '@/types/workspaces';

import { v4 as uuidv4 } from 'uuid';

export const generateMockWorkspaceWorkloads = (
  n: number,
  catalogItem: Pick<WorkspaceCatalogItem, 'id' | 'name'>,
  status: Workload['status'],
  type: Workload['type'],
): Workload[] => {
  const template = {
    id: '',
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    createdBy: 'user@example.com',
    updatedBy: null,
    namespace: 'test-namespace',
    description: null,
    endpoints: {},
    displayName: '',
    name: '',
    status,
    type,
    chartId: catalogItem.id,
    datasetId: null,
  };
  // Deployed workload names leave out the catalog item's published-name prefix.
  const name = catalogItem.name.replace(/^aiworkload-/, '');

  const workloads = Array.from({ length: n }, () => {
    const workloadId = uuidv4();

    return {
      ...template,
      id: workloadId,
      createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      displayName: `${name}-${new Date()
        .toISOString()
        .replace(/[-:.TZ]/g, '')
        .slice(0, 14)}`,
      name: `wb-${name}-${Math.floor(Math.random() * 1000000000)}-${workloadId.slice(0, 4)}`,
      status,
      type,
    };
  });

  return workloads;
};
