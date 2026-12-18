// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { getServerSession } from 'next-auth';
import { serverSideTranslations } from 'next-i18next/serverSideTranslations';

import {
  getWorkloadMetrics,
  getWorkloadVramUtilization,
  getWorkloadGpuUtilization,
  getWorkloadPowerUsage,
  deleteWorkload,
} from '@/services/app';

import { WorkloadType } from '@amdenterpriseai/types';
import { WorkloadStatus } from '@/types/enums/workloads';
import { WorkloadResponse, WorkloadMetricsDetails } from '@/types/workloads';
import { getWorkload } from '@/services/server/workloads';
import { getClusterNodes } from '@/services/server/clusters';

import { generateClusterNodesMock } from '@/__mocks__/utils/cluster-mock';

import WorkloadDetailPage, { getServerSideProps } from '@/pages/workloads/[id]';

import wrapper from '@/__tests__/ProviderWrapper';
import { Mock } from 'vitest';

const mockWorkload: WorkloadResponse = {
  id: 'workload-123',
  type: WorkloadType.INFERENCE,
  displayName: 'aim-inference-llama3.3-70b-instruct',
  createdBy: 'user@amd.com',
  createdAt: '2025-10-07T19:48:00Z',
  updatedAt: '2025-10-07T19:53:00Z',
  status: WorkloadStatus.RUNNING,
  projectId: 'project-1',
  clusterId: 'cluster-1',
};

const mockWorkloadMetrics: WorkloadMetricsDetails = {
  id: 'workload-123',
  name: 'aim-inference-llama3.3-70b-instruct',
  createdBy: 'user@amd.com',
  createdAt: '2025-10-07T19:48:00Z',
  updatedAt: '2025-10-07T19:53:00Z',
  clusterName: 'demo-cluster',
  clusterId: 'cluster-1',
  nodesInUse: 1,
  gpuDevicesInUse: 2,
  queueTime: 30,
  runningTime: 600,
};

const mockClusterNodes = generateClusterNodesMock(2);

const mockBack = vi.fn();
const mockReplace = vi.fn();
const mockPush = vi.fn();
const mockToastSuccess = vi.fn();
const mockToastError = vi.fn();
const mockUseIsLoading = vi.fn();

vi.mock('next-i18next', async (importOriginal) => {
  const actual = await importOriginal<typeof import('next-i18next')>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (key: string) => key,
      i18n: { language: 'en' },
    }),
  };
});

vi.mock('@/services/app', async (importOriginal) => ({
  ...(await importOriginal()),
  deleteWorkload: vi.fn(),
  getWorkloadMetrics: vi.fn(),
  getWorkloadVramUtilization: vi.fn(),
  getWorkloadGpuUtilization: vi.fn(),
  getWorkloadPowerUsage: vi.fn(),
}));

vi.mock('next-auth', () => ({
  getServerSession: vi.fn(),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: vi.fn(),
}));

vi.mock('@/services/server/workloads', () => ({
  getWorkload: vi.fn(),
}));

vi.mock('@/services/server/clusters', () => ({
  getClusterNodes: vi.fn(),
}));

vi.mock('@amdenterpriseai/hooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@amdenterpriseai/hooks')>()),
  useIsLoading: (...args: unknown[]) => mockUseIsLoading(...args),
  useSystemToast: () => ({
    toast: { success: mockToastSuccess, error: mockToastError },
  }),
}));

vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: 'workload-123' },
    isReady: true,
    back: mockBack,
    replace: mockReplace,
    push: mockPush,
  }),
}));

const renderPage = (overrides?: Partial<WorkloadResponse>) =>
  render(
    <WorkloadDetailPage
      workload={{ ...mockWorkload, ...overrides }}
      clusterNodes={mockClusterNodes}
    />,
    { wrapper },
  );

describe('Workload detail page', () => {
  beforeEach(() => {
    vi.mocked(getWorkloadMetrics).mockResolvedValue(mockWorkloadMetrics);
    vi.mocked(getWorkloadVramUtilization).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    });
    vi.mocked(getWorkloadGpuUtilization).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    });
    vi.mocked(getWorkloadPowerUsage).mockResolvedValue({
      gpuDevices: [],
      range: { start: '', end: '' },
    });
    mockBack.mockClear();
    mockReplace.mockClear();
    mockPush.mockClear();
    mockToastSuccess.mockClear();
    mockToastError.mockClear();
    mockUseIsLoading.mockReturnValue(false);
    vi.mocked(getServerSession).mockResolvedValue({
      accessToken: 'token-workload',
    } as any);
    vi.mocked(serverSideTranslations).mockResolvedValue({ i18n: true } as any);
    vi.mocked(getWorkload).mockResolvedValue(mockWorkload as any);
    vi.mocked(getClusterNodes).mockResolvedValue({
      data: mockClusterNodes,
    } as any);
  });

  it('should not crash the page', async () => {
    let container!: HTMLElement;
    await act(async () => {
      const result = renderPage();
      container = result.container;
    });
    await waitFor(() => {
      expect(
        screen.getByText('workloads:details.sections.resourceUtilization'),
      ).toBeInTheDocument();
    });
    expect(container).toBeTruthy();
  });

  it('should render Resource utilization section title', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByText('workloads:details.sections.resourceUtilization'),
      ).toBeInTheDocument();
    });
  });

  it('should render workload name and status', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      const nameElements = screen.getAllByText(
        'aim-inference-llama3.3-70b-instruct',
      );
      expect(nameElements.length).toBeGreaterThan(0);
      expect(nameElements[0]).toBeInTheDocument();
    });
    expect(screen.getByText('status.Running')).toBeInTheDocument();
  });

  it('should render Information section', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByText('workloads:details.sections.workloadInformation'),
      ).toBeInTheDocument();
    });
  });

  it('should show no GPU metrics message when gpu devices data is empty', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByText('workloads:details.fields.noGpuMetrics'),
      ).toBeInTheDocument();
    });
  });

  it('should call getWorkloadMetrics with id from router', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(getWorkloadMetrics as Mock).toHaveBeenCalledWith('workload-123');
    });
  });

  it('should call each GPU metric endpoint with id and time range', async () => {
    await act(async () => {
      renderPage();
    });

    const expectedArgs = [
      'workload-123',
      expect.objectContaining({
        start: expect.any(String),
        end: expect.any(String),
      }),
    ];

    await waitFor(() => {
      expect(getWorkloadVramUtilization as Mock).toHaveBeenCalledWith(
        ...expectedArgs,
      );
      expect(getWorkloadGpuUtilization as Mock).toHaveBeenCalledWith(
        ...expectedArgs,
      );
      expect(getWorkloadPowerUsage as Mock).toHaveBeenCalledWith(
        ...expectedArgs,
      );
    });
  });

  it('should render back button', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByRole('button', { name: 'workloads:details.actions.back' }),
      ).toBeInTheDocument();
    });
  });

  it('should navigate back when back button is clicked', async () => {
    const user = userEvent.setup();
    await act(async () => {
      renderPage();
    });

    await user.click(
      screen.getByRole('button', { name: 'workloads:details.actions.back' }),
    );
    expect(mockBack).toHaveBeenCalled();
  });

  it('should render Delete button', async () => {
    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByRole('button', {
          name: 'workloads:details.actions.delete',
        }),
      ).toBeInTheDocument();
    });
  });

  it('should disable Delete button when workload status is Deleting', async () => {
    await act(async () => {
      renderPage({ status: WorkloadStatus.DELETING });
    });

    await waitFor(() => {
      expect(
        screen.getByRole('button', {
          name: 'workloads:details.actions.delete',
        }),
      ).toBeDisabled();
    });
  });

  it('should disable Delete button when workload status is Deleted', async () => {
    await act(async () => {
      renderPage({ status: WorkloadStatus.DELETED });
    });

    await waitFor(() => {
      expect(
        screen.getByRole('button', {
          name: 'workloads:details.actions.delete',
        }),
      ).toBeDisabled();
    });
  });

  it('should open delete modal and call deleteWorkload on confirm', async () => {
    const user = userEvent.setup();
    vi.mocked(deleteWorkload).mockResolvedValue(undefined);

    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByRole('button', {
          name: 'workloads:details.actions.delete',
        }),
      ).toBeInTheDocument();
    });

    await user.click(
      screen.getByRole('button', {
        name: 'workloads:details.actions.delete',
      }),
    );

    await waitFor(() => {
      expect(
        screen.getByText('list.actions.delete.confirmation.title'),
      ).toBeInTheDocument();
    });

    await user.click(screen.getByTestId('confirm-button'));

    await waitFor(() => {
      expect(deleteWorkload as Mock).toHaveBeenCalledWith(
        'workload-123',
        expect.any(Object),
      );
    });
    await waitFor(() => {
      expect(mockToastSuccess).toHaveBeenCalledWith(
        'workloads:list.actions.delete.notification.success',
      );
      expect(mockBack).toHaveBeenCalled();
    });
  });

  it('shows error toast when delete workload fails', async () => {
    const user = userEvent.setup();
    vi.mocked(deleteWorkload).mockRejectedValue(new Error('delete failed'));

    await act(async () => {
      renderPage();
    });
    await user.click(
      screen.getByRole('button', {
        name: 'workloads:details.actions.delete',
      }),
    );
    await user.click(screen.getByTestId('confirm-button'));

    await waitFor(() => {
      expect(mockToastError).toHaveBeenCalledWith(
        'workloads:list.actions.delete.notification.error',
        expect.any(Error),
      );
    });
  });

  it('shows loading skeleton when metrics are loading and no gpu devices are ready', async () => {
    mockUseIsLoading.mockReturnValue(true);
    await act(async () => {
      renderPage();
    });

    expect(
      screen.getAllByText('details.fields.memoryUtilization').length,
    ).toBeGreaterThan(0);
    expect(
      screen.queryByText('workloads:details.fields.noGpuMetrics'),
    ).not.toBeInTheDocument();
  });

  it('should render GPU device metrics with View all metrics button', async () => {
    const gpuNode = mockClusterNodes[0];
    const baseDevice = {
      gpuUuid: 'gpu-0',
      gpuId: '0',
      hostname: gpuNode.name,
    };
    const range = {
      start: '2025-10-07T19:00:00Z',
      end: '2025-10-07T20:00:00Z',
    };

    vi.mocked(getWorkloadVramUtilization).mockResolvedValue({
      gpuDevices: [
        {
          ...baseDevice,
          metric: {
            seriesLabel: 'vramUtilizationPct',
            values: [{ timestamp: '2025-10-07T19:00:00Z', value: 50 }],
          },
        },
      ],
      range,
    });
    vi.mocked(getWorkloadGpuUtilization).mockResolvedValue({
      gpuDevices: [
        {
          ...baseDevice,
          metric: {
            seriesLabel: 'gpuActivityPct',
            values: [{ timestamp: '2025-10-07T19:00:00Z', value: 60 }],
          },
        },
      ],
      range,
    });
    vi.mocked(getWorkloadPowerUsage).mockResolvedValue({
      gpuDevices: [
        {
          ...baseDevice,
          metric: {
            seriesLabel: 'power_usage_w',
            values: [{ timestamp: '2025-10-07T19:00:00Z', value: 200 }],
          },
        },
      ],
      range,
    });

    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(screen.getByText('gpu-1')).toBeInTheDocument();
      expect(
        screen.getByText(`(${gpuNode.name})`, { exact: false }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole('button', {
          name: 'details.fields.viewAllMetrics',
        }),
      ).toBeInTheDocument();
    });
  });

  it('should navigate to correct node page when View all metrics is clicked', async () => {
    const user = userEvent.setup();
    const gpuNode = mockClusterNodes[0];
    const baseDevice = {
      gpuUuid: 'gpu-0',
      gpuId: '0',
      hostname: gpuNode.name,
    };
    const range = {
      start: '2025-10-07T19:00:00Z',
      end: '2025-10-07T20:00:00Z',
    };

    vi.mocked(getWorkloadVramUtilization).mockResolvedValue({
      gpuDevices: [
        {
          ...baseDevice,
          metric: {
            seriesLabel: 'vramUtilizationPct',
            values: [{ timestamp: '2025-10-07T19:00:00Z', value: 50 }],
          },
        },
      ],
      range,
    });
    vi.mocked(getWorkloadGpuUtilization).mockResolvedValue({
      gpuDevices: [
        {
          ...baseDevice,
          metric: {
            seriesLabel: 'gpuActivityPct',
            values: [{ timestamp: '2025-10-07T19:00:00Z', value: 60 }],
          },
        },
      ],
      range,
    });
    vi.mocked(getWorkloadPowerUsage).mockResolvedValue({
      gpuDevices: [
        {
          ...baseDevice,
          metric: {
            seriesLabel: 'power_usage_w',
            values: [{ timestamp: '2025-10-07T19:00:00Z', value: 200 }],
          },
        },
      ],
      range,
    });

    await act(async () => {
      renderPage();
    });

    await waitFor(() => {
      expect(
        screen.getByRole('button', {
          name: 'details.fields.viewAllMetrics',
        }),
      ).toBeInTheDocument();
    });

    await user.click(
      screen.getByRole('button', {
        name: 'details.fields.viewAllMetrics',
      }),
    );

    expect(mockPush).toHaveBeenCalledWith(
      `/clusters/cluster-1/nodes/${gpuNode.id}`,
    );
  });

  describe('getServerSideProps', () => {
    it('returns workload and cluster nodes when server requests succeed', async () => {
      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: 'workload-123' },
      } as any);

      expect(getWorkload).toHaveBeenCalledWith({
        accessToken: 'token-workload',
        workloadId: 'workload-123',
      });
      expect(getClusterNodes).toHaveBeenCalledWith(
        'cluster-1',
        'token-workload',
      );
      expect(serverSideTranslations).toHaveBeenCalledWith('en', [
        'common',
        'sharedComponents',
        'workloads',
      ]);
      expect(result).toEqual({
        props: {
          i18n: true,
          pageBreadcrumb: [{ title: 'Workload details' }],
          workload: mockWorkload,
          clusterNodes: mockClusterNodes,
        },
      });
    });

    it('uses empty cluster nodes when cluster nodes lookup fails', async () => {
      vi.mocked(getClusterNodes).mockRejectedValue(new Error('nodes failed'));

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: 'workload-123' },
      } as any);

      expect(result).toEqual({
        props: {
          i18n: true,
          pageBreadcrumb: [{ title: 'Workload details' }],
          workload: mockWorkload,
          clusterNodes: [],
        },
      });
    });

    it('returns redirect when workload lookup fails', async () => {
      vi.mocked(getWorkload).mockRejectedValue(new Error('workload failed'));

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: 'workload-123' },
      } as any);

      expect(result).toEqual({
        redirect: { destination: '/', permanent: false },
      });
    });
  });
});
