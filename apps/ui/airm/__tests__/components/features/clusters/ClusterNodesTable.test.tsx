// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import { ClusterNodesTable } from '@/components/features/clusters/ClusterNodes/ClusterNodesTable';
import { ClusterNodesTableField } from '@/types/enums/cluster-nodes-table-field';

const mockRouterPush = vi.fn();
const mockGetNodeDisplayStatus = vi.fn();

let tableProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}));

vi.mock('next/router', () => ({
  default: {
    push: (...args: any[]) => mockRouterPush(...args),
  },
}));

vi.mock('@amdenterpriseai/utils/app', () => ({
  displayBytesInGigabytes: (bytes: number) => `${bytes} bytes`,
  displayFixedNumber: (v: number) => `${v}`,
}));

vi.mock('@/utils/node-status', () => ({
  getNodeDisplayStatus: (...args: any[]) => mockGetNodeDisplayStatus(...args),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ClientSideDataTable: (props: any) => {
    tableProps = props;
    return <div>cluster-nodes-table</div>;
  },
}));

describe('ClusterNodesTable', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tableProps = undefined;
    mockGetNodeDisplayStatus.mockReturnValue('healthy');
  });

  it('covers custom renderers, comparator, and row press navigation', () => {
    const withGpu = {
      id: 'n1',
      name: 'node-1',
      status: 'READY',
      cpuMilliCores: 4000,
      memoryBytes: 1024,
      gpuCount: 2,
      gpuInfo: { name: 'MI300', memoryBytesPerDevice: 10 },
    } as any;

    const withoutGpu = {
      id: 'n2',
      name: 'node-2',
      status: 'UNKNOWN',
      cpuMilliCores: 2000,
      memoryBytes: 2048,
      gpuCount: 0,
      gpuInfo: undefined,
    } as any;

    render(
      <ClusterNodesTable
        clusterId="cluster-1"
        clusterNodes={[withGpu, withoutGpu]}
      />,
    );

    expect(tableProps).toBeTruthy();

    expect(
      tableProps.customRenderers[ClusterNodesTableField.STATUS](withGpu),
    ).toBe('detail.status.healthy');
    expect(
      tableProps.customRenderers[ClusterNodesTableField.CPU_CORES](withGpu),
    ).toBe('4');
    expect(
      tableProps.customRenderers[ClusterNodesTableField.MEMORY](withGpu),
    ).toBe('1024 bytes');
    expect(
      tableProps.customRenderers[ClusterNodesTableField.GPU_TYPE](withGpu),
    ).toBe('MI300');
    expect(
      tableProps.customRenderers[ClusterNodesTableField.GPU_TYPE](withoutGpu),
    ).toBe('-');
    expect(
      tableProps.customRenderers[ClusterNodesTableField.GPU_MEMORY](withGpu),
    ).toBe('20 bytes');
    expect(
      tableProps.customRenderers[ClusterNodesTableField.GPU_MEMORY](withoutGpu),
    ).toBe('-');

    expect(
      tableProps.customComparator[ClusterNodesTableField.GPU_MEMORY](
        withGpu,
        withoutGpu,
      ),
    ).toBe(20);
    expect(
      tableProps.customComparator[ClusterNodesTableField.GPU_MEMORY](
        withoutGpu,
        withGpu,
      ),
    ).toBe(-20);

    tableProps.onRowPressed('n2');
    expect(mockRouterPush).toHaveBeenCalledWith('/clusters/cluster-1/nodes/n2');
  });
});
