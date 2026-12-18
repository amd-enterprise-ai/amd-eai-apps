// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { getServerSession } from 'next-auth';
import { serverSideTranslations } from 'next-i18next/serverSideTranslations';

import { useAccessControl } from '@/hooks/useAccessControl';

import { getCluster } from '@/services/app';
import { updateProject } from '@/services/app';

import { fetchProjectSecrets } from '@/services/app';
import { fetchProjectStorages } from '@/services/app';
import {
  getProject,
  getCluster as getServerCluster,
  getProjectSecrets,
  getProjectStorages,
  getSecrets,
  getStorages,
} from '@/services/server';

import { generateMockProjectWithMembers } from '@/__mocks__/utils/project-mock';

import { Cluster } from '@/types/clusters';
import { ClusterStatus } from '@/types/enums/cluster-status';
import { QuotaResource } from '@/types/enums/quotas';
import { UserRole } from '@amdenterpriseai/types';

import ProjectEditPage, {
  getServerSideProps,
} from '@/pages/projects/[id]/edit';

import wrapper from '@/__tests__/ProviderWrapper';
import '@testing-library/jest-dom';
import { Mock } from 'vitest';

vi.mock('@/services/app', async (importOriginal) => {
  return {
    ...(await importOriginal()),
    updateProject: vi.fn(),
    fetchProjectSecrets: vi.fn(),
    fetchProjectStorages: vi.fn(),
    getCluster: vi.fn(),
  };
});

vi.mock('next-auth', () => ({
  getServerSession: vi.fn(),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: vi.fn(),
}));

vi.mock('@/services/server', () => ({
  getProject: vi.fn(),
  getCluster: vi.fn(),
  getProjectSecrets: vi.fn(),
  getProjectStorages: vi.fn(),
  getSecrets: vi.fn(),
  getStorages: vi.fn(),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: vi.fn(() => ({
    isRoleManagementEnabled: true,
    isInviteEnabled: true,
    isAdministrator: true,
  })),
}));

vi.mock('next-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
  Trans: ({ children }: { children: React.ReactNode }) => children,
}));

const mockRouterPush = vi.fn();
vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: 'cluster-1' },
    push: mockRouterPush,
  }),
}));

const mockCluster: Cluster = {
  id: 'cluster-1',
  name: 'Cluster 1',
  status: ClusterStatus.HEALTHY,
  lastHeartbeatAt: new Date().toISOString(),
  availableResources: {
    [QuotaResource.CPU]: 8000,
    [QuotaResource.RAM]: 16000,
    [QuotaResource.DISK]: 100000,
    [QuotaResource.GPU]: 4,
  },
  allocatedResources: {
    [QuotaResource.CPU]: 4000,
    [QuotaResource.RAM]: 8000,
    [QuotaResource.DISK]: 50000,
    [QuotaResource.GPU]: 2,
  },
  totalNodeCount: 2,
  availableNodeCount: 1,
  assignedQuotaCount: 1,
  createdAt: new Date().toISOString(),
  gpuAllocationPercentage: 50.0,
  cpuAllocationPercentage: 50.0,
  memoryAllocationPercentage: 50.0,
};

describe('projects/[id]', () => {
  const mockUpdateProject = updateProject as Mock;
  const mockProject = generateMockProjectWithMembers(0, 0);

  const renderProjectEditPage = (
    props?: Partial<React.ComponentProps<typeof ProjectEditPage>>,
  ) => {
    return render(
      <ProjectEditPage
        project={mockProject}
        cluster={props?.cluster ?? mockCluster}
        projectSecrets={props?.projectSecrets ?? []}
        projectStorages={props?.projectStorages ?? []}
        secrets={props?.secrets ?? []}
        storages={props?.storages ?? []}
        {...props}
      />,
      { wrapper },
    );
  };

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getServerSession).mockResolvedValue({
      accessToken: 'token-abc',
      user: { roles: [UserRole.PLATFORM_ADMIN] },
    } as any);
    vi.mocked(serverSideTranslations).mockResolvedValue({
      _nextI18Next: {
        initialI18nStore: {
          en: {
            projects: {
              title: 'Projects',
              settings: { navigation: 'Settings' },
            },
          },
        },
      },
      i18n: true,
    } as any);
    vi.mocked(getProject).mockResolvedValue(mockProject as any);
    vi.mocked(getProjectSecrets).mockResolvedValue({ data: [] } as any);
    vi.mocked(getProjectStorages).mockResolvedValue({ data: [] } as any);
    vi.mocked(getSecrets).mockResolvedValue({
      data: [{ id: 'secret-1' }],
    } as any);
    vi.mocked(getStorages).mockResolvedValue({
      data: [{ id: 'storage-1' }],
    } as any);
  });

  it('should not crash the page', () => {
    const { container } = renderProjectEditPage({ cluster: mockCluster });
    expect(container).toBeTruthy();
  });

  it('should call getCluster on page load with current cluster id', () => {
    renderProjectEditPage({ cluster: mockCluster });
    expect(getCluster).toHaveBeenCalledWith(mockCluster.id);
  });

  it('should show users tab when access management is enabled', () => {
    act(() => {
      renderProjectEditPage();
    });

    expect(screen.getByText('tab.users.title')).toBeInTheDocument();
  });

  it('should show users tab but hide invited users when invite is disabled but access management is enabled', () => {
    // Mock useAccessControl to return enabled access management but disabled invite
    const mockedUseAccessControl = useAccessControl as Mock;
    mockedUseAccessControl.mockReturnValue({
      isAccessManagementEnabled: true,
      isInviteEnabled: false,
      isAdministrator: true,
    });

    act(() => {
      renderProjectEditPage();
    });

    expect(screen.getByText('tab.users.title')).toBeInTheDocument();

    // Reset mock for other tests
    mockedUseAccessControl.mockReturnValue({
      isAccessManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: true,
    });
  });

  it('should switch between tabs correctly', () => {
    act(() => {
      renderProjectEditPage({ cluster: mockCluster });
    });

    // Test switching to secrets tab
    const secretsTab = screen.getByText('tab.secrets.title');
    fireEvent.click(secretsTab);
    expect(secretsTab).toBeInTheDocument();

    // Test switching to storages tab
    const storagesTab = screen.getByText('tab.storages.title');
    fireEvent.click(storagesTab);
    expect(storagesTab).toBeInTheDocument();

    // Test switching to users tab
    const usersTab = screen.getByText('tab.users.title');
    fireEvent.click(usersTab);
    expect(usersTab).toBeInTheDocument();

    expect(
      screen.getByText('settings.membersAndInvitedUsers.members.title'),
    ).toBeInTheDocument();

    // Test switching back to quota tab
    const quotaTab = screen.getByText('tab.quota.title');
    fireEvent.click(quotaTab);
    expect(quotaTab).toBeInTheDocument();

    // Test switching back to details tab
    const detailsTab = screen.getByText('tab.details.title');
    fireEvent.click(detailsTab);
    expect(detailsTab).toBeInTheDocument();

    expect(
      screen.getByText('modal.create.form.preemption.sectionTitle'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('settings.form.deleteProject.title'),
    ).toBeInTheDocument();
  });

  it('fetchProjectSecrets the page', () => {
    act(() => {
      renderProjectEditPage();
    });
    fireEvent.click(screen.getByText('tab.secrets.title'));
    expect(fetchProjectSecrets as Mock).toHaveBeenCalled();
  });

  it('fetchProjectStorages the page', () => {
    act(() => {
      renderProjectEditPage();
    });

    fireEvent.click(screen.getByText('tab.storages.title'));

    expect(fetchProjectStorages as Mock).toHaveBeenCalled();
  });

  it('back button pressed will go to dashboard page', () => {
    const { container } = renderProjectEditPage({ cluster: mockCluster });
    fireEvent.click(screen.getByLabelText('actions.back'));
    expect(mockRouterPush).toHaveBeenCalledWith(`/projects/${mockProject.id}`);
  });

  it('on Details tab, team member sees read-only pre-emption banner and no delete section', () => {
    const mockedUseAccessControl = useAccessControl as Mock;
    const adminAccessControl = {
      isRoleManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: true,
    };
    mockedUseAccessControl.mockReturnValue({
      isRoleManagementEnabled: true,
      isInviteEnabled: true,
      isAdministrator: false,
    });

    try {
      act(() => {
        renderProjectEditPage({ cluster: mockCluster });
      });

      fireEvent.click(screen.getByText('tab.details.title'));

      expect(
        screen.getByText(
          'settings.form.basicInfo.preemption.readonly.bannerDescriptionDisabled',
        ),
      ).toBeInTheDocument();
      expect(
        screen.queryByText('settings.form.deleteProject.title'),
      ).not.toBeInTheDocument();
    } finally {
      mockedUseAccessControl.mockReturnValue(adminAccessControl);
    }
  });

  describe('getServerSideProps', () => {
    it('returns project settings page props for platform admin', async () => {
      vi.mocked(getServerCluster).mockResolvedValue(mockCluster as any);

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: mockProject.id },
      } as any);

      expect(getProject).toHaveBeenCalledWith(mockProject.id, 'token-abc');
      expect(getServerCluster).toHaveBeenCalledWith(
        mockProject.clusterId,
        'token-abc',
      );
      expect(getProjectSecrets).toHaveBeenCalledWith(
        'token-abc',
        mockProject.id,
      );
      expect(getProjectStorages).toHaveBeenCalledWith(
        'token-abc',
        mockProject.id,
      );
      expect(getSecrets).toHaveBeenCalledWith('token-abc');
      expect(getStorages).toHaveBeenCalledWith('token-abc');
      expect(result).toEqual({
        props: expect.objectContaining({
          i18n: true,
          cluster: mockCluster,
          project: mockProject,
          pageBreadcrumb: [
            { title: 'Projects', href: '/projects' },
            { title: mockProject.name, href: `/projects/${mockProject.id}` },
            { title: 'Settings', href: `/projects/${mockProject.id}/edit` },
          ],
          secrets: [{ id: 'secret-1' }],
          storages: [{ id: 'storage-1' }],
          projectSecrets: [],
          projectStorages: [],
        }),
      });
    });

    it('returns empty secrets/storages for non-admin users', async () => {
      vi.mocked(getServerSession).mockResolvedValue({
        accessToken: 'token-abc',
        user: { roles: [] },
      } as any);
      vi.mocked(getServerCluster).mockResolvedValue(mockCluster as any);

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: mockProject.id },
      } as any);

      expect(getSecrets).not.toHaveBeenCalled();
      expect(getStorages).not.toHaveBeenCalled();
      expect(result).toEqual({
        props: expect.objectContaining({
          secrets: [],
          storages: [],
        }),
      });
    });

    it('redirects when project loading fails', async () => {
      vi.mocked(getProject).mockRejectedValue(new Error('missing project'));

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: mockProject.id },
      } as any);

      expect(result).toEqual({
        redirect: {
          destination: '/',
          permanent: false,
        },
      });
    });

    it('handles missing session and undefined data payload fallbacks', async () => {
      vi.mocked(getServerSession).mockResolvedValue(null as any);
      vi.mocked(getServerCluster).mockResolvedValue(mockCluster as any);
      vi.mocked(getProjectSecrets).mockResolvedValue(undefined as any);
      vi.mocked(getProjectStorages).mockResolvedValue(undefined as any);

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: mockProject.id },
      } as any);

      expect(getSecrets).not.toHaveBeenCalled();
      expect(getStorages).not.toHaveBeenCalled();
      expect(result).toEqual({
        props: expect.objectContaining({
          session: null,
          secrets: [],
          storages: [],
          projectSecrets: [],
          projectStorages: [],
        }),
      });
    });

    it('falls back to empty arrays when admin secret/storage payloads are undefined', async () => {
      vi.mocked(getServerCluster).mockResolvedValue(mockCluster as any);
      vi.mocked(getSecrets).mockResolvedValue(undefined as any);
      vi.mocked(getStorages).mockResolvedValue(undefined as any);

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: mockProject.id },
      } as any);

      expect(result).toEqual({
        props: expect.objectContaining({
          secrets: [],
          storages: [],
        }),
      });
    });
  });
});
