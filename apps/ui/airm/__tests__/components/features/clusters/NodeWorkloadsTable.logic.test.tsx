// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { render } from '@testing-library/react';

import { NodeWorkloadsTable } from '@/components/features/clusters/NodeWorkloadsTable/NodeWorkloadsTable';
import { NodeWorkloadsTableField } from '@/types/enums/node-workloads-table-field';

const mockUseQuery = vi.fn();
const mockRouterPush = vi.fn();

let tableProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: (k: string) => k,
  }),
}));

vi.mock('next/router', () => ({
  default: {
    push: (...args: any[]) => mockRouterPush(...args),
  },
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@/utils/cluster-nodes', () => ({
  getClusterNodeQueryKeyPrefix: () => ['cluster', 'c1', 'node', 'n1'],
}));

vi.mock('@/services/app', () => ({
  fetchNodeWorkloadsMetrics: vi.fn(),
  getClusterProjects: vi.fn(),
}));

vi.mock('@amdenterpriseai/utils/app', () => ({
  displayMegabytesInGigabytes: (v: number) => `${v} MB`,
  displayTimestamp: () => 'formatted-time',
  getWorkloadTypeVariants: () => ({}),
}));

vi.mock('@/utils/workloads', () => ({
  getWorkloadStatusVariants: () => ({}),
}));

vi.mock('@amdenterpriseai/components', () => ({
  ChipDisplay: ({ type }: any) => <span>{type}</span>,
  StatusDisplay: ({ type }: any) => <span>{type}</span>,
  ClientSideDataTable: (props: any) => {
    tableProps = props;
    return <div>table</div>;
  },
}));

vi.mock(
  '@/components/features/clusters/NodeWorkloadsTable/WorkloadGpuDevicesDetail',
  () => ({
    WorkloadGpuDevicesDetail: ({ devicesLabel }: any) => (
      <span>{devicesLabel}</span>
    ),
  }),
);

describe('NodeWorkloadsTable logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tableProps = undefined;
  });

  it('covers empty data and partial-data fallback branches', () => {
    mockUseQuery
      .mockImplementationOnce(() => ({
        data: undefined,
        isLoading: false,
        isFetching: false,
      }))
      .mockImplementationOnce(() => ({ data: undefined }));

    render(
      <NodeWorkloadsTable clusterId="c1" nodeId="n1" nodeName="worker-1" />,
    );
    expect(tableProps.data).toEqual([]);

    mockUseQuery
      .mockImplementationOnce(() => ({
        data: {
          data: [
            {
              id: 'w1',
              projectId: 'p-missing',
              displayName: 'workload-1',
              status: 'RUNNING',
              type: undefined,
              vram: 1024,
              createdAt: '',
              gpuDevices: [],
            },
          ],
        },
        isLoading: false,
        isFetching: false,
      }))
      .mockImplementationOnce(() => ({ data: undefined }));

    render(
      <NodeWorkloadsTable clusterId="c1" nodeId="n1" nodeName="worker-1" />,
    );
    expect(tableProps.data).toHaveLength(1);
    expect(tableProps.data[0].project).toBeUndefined();

    expect(
      tableProps.customRenderers[NodeWorkloadsTableField.CREATED_AT](
        tableProps.data[0],
      ),
    ).toBe('-');
    expect(
      tableProps.customRenderers[NodeWorkloadsTableField.PROJECT](
        tableProps.data[0],
      ),
    ).toBe('-');

    const unknownTypeNode = tableProps.customRenderers[
      NodeWorkloadsTableField.TYPE
    ](tableProps.data[0]);
    expect(unknownTypeNode.props.type).toBe('common:error.misc.unknownEntity');
    expect(tableProps.rowActions(tableProps.data[0])).toEqual([]);
  });

  it('covers mapped project row action and row press navigation', () => {
    mockUseQuery
      .mockImplementationOnce(() => ({
        data: {
          data: [
            {
              id: 'w2',
              projectId: 'p1',
              displayName: 'workload-2',
              status: 'RUNNING',
              type: 'TRAINING',
              vram: 2048,
              createdAt: '2026-01-01T00:00:00.000Z',
              gpuDevices: [{ id: 'gpu-1', name: 'gpu-1' }],
            },
          ],
        },
        isLoading: false,
        isFetching: false,
      }))
      .mockImplementationOnce(() => ({
        data: { data: [{ id: 'p1', name: 'project-1' }] },
      }));

    render(
      <NodeWorkloadsTable clusterId="c1" nodeId="n1" nodeName="worker-1" />,
    );

    const row = tableProps.data[0];
    const actions = tableProps.rowActions(row);
    expect(actions).toHaveLength(1);
    actions[0].onPress();
    expect(mockRouterPush).toHaveBeenCalledWith('/projects/p1');

    tableProps.onRowPressed('w2');
    expect(mockRouterPush).toHaveBeenCalledWith('/workloads/w2');
  });
});
