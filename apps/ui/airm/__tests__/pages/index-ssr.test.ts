// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { describe, it, expect, vi, beforeEach } from 'vitest';

// IMPORTANT: Mocks must be declared BEFORE importing the page module
vi.mock('next-auth', () => ({ getServerSession: vi.fn() }));
vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: vi.fn().mockResolvedValue({}),
}));
vi.mock('@/services/server', () => ({ getClusterStats: vi.fn() }));
vi.mock('@amdenterpriseai/utils/server', () => ({ authOptions: {} }));
vi.mock('@amdenterpriseai/utils/app', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@amdenterpriseai/utils/app')>();
  return { ...actual, getFirstAccessibleRoute: vi.fn() };
});

import { getServerSession } from 'next-auth';
import { getFirstAccessibleRoute } from '@amdenterpriseai/utils/app';
import { serverSideTranslations } from 'next-i18next/serverSideTranslations';
import { getClusterStats } from '@/services/server';
import { UserRole } from '@amdenterpriseai/types';
import { getServerSideProps } from '@/pages';

// Helper creators
const createSession = (overrides: Record<string, any> = {}) => ({
  user: {
    email: 'admin@example.com',
    roles: [UserRole.PLATFORM_ADMIN],
    ...overrides.user,
  },
  accessToken: 'token',
  ...overrides,
});

// Handy cast for the vi mock
const getServerSessionMock = getServerSession as unknown as ReturnType<
  typeof vi.fn
>;

describe('pages/index getServerSideProps', () => {
  beforeEach(async () => {
    vi.clearAllMocks();
    const actual = await vi.importActual<
      typeof import('@amdenterpriseai/utils/app')
    >('@amdenterpriseai/utils/app');
    vi.mocked(getFirstAccessibleRoute).mockImplementation(
      actual.getFirstAccessibleRoute,
    );
  });

  it('redirects non-admin users to first accessible route', async () => {
    getServerSessionMock.mockResolvedValue(
      createSession({ user: { roles: [] } }),
    );
    const result: any = await getServerSideProps({
      locale: 'en',
      req: {},
      res: {},
    } as any);
    expect(result.redirect.destination).toBe('/clusters');
    expect(result.props).toBeUndefined();
  });

  it('treats a missing session as a user without roles', async () => {
    getServerSessionMock.mockResolvedValue(null);
    const result: any = await getServerSideProps({
      locale: 'en',
      req: {},
      res: {},
    } as any);
    expect(result.redirect.destination).toBe('/clusters');
  });

  it.each([
    ['the dashboard', '/'],
    ['no page', undefined],
  ])(
    'shows the dashboard to a non-admin whose first accessible route is %s',
    async (_label, destination) => {
      getServerSessionMock.mockResolvedValue(
        createSession({ user: { roles: [] } }),
      );
      vi.mocked(getFirstAccessibleRoute).mockReturnValueOnce(
        destination as string,
      );
      vi.mocked(getClusterStats).mockResolvedValueOnce({
        totalClusterCount: 1,
      } as any);
      const result: any = await getServerSideProps({
        locale: 'en',
        req: {},
        res: {},
      } as any);
      expect(result.redirect).toBeUndefined();
      expect(result.props.clusterStats).toEqual({ totalClusterCount: 1 });
    },
  );

  it('returns props with clusterStats when admin session valid', async () => {
    getServerSessionMock.mockResolvedValue(createSession());
    vi.mocked(getClusterStats).mockResolvedValueOnce({
      totalClusterCount: 1,
      totalNodeCount: 2,
      availableNodeCount: 2,
      totalGpuNodeCount: 1,
      totalGpuCount: 4,
      availableGpuCount: 4,
      allocatedGpuCount: 0,
    });
    const result: any = await getServerSideProps({
      locale: 'en',
      req: {},
      res: {},
    } as any);
    expect(serverSideTranslations).toHaveBeenCalled();
    expect(getClusterStats).toHaveBeenCalled();
    expect(result.props.clusterStats).toEqual(
      expect.objectContaining({ totalClusterCount: 1, totalGpuCount: 4 }),
    );
  });

  it('redirects to root when cluster stats request fails', async () => {
    getServerSessionMock.mockResolvedValue(createSession());
    vi.mocked(getClusterStats).mockRejectedValueOnce(new Error('stats failed'));
    const result: any = await getServerSideProps({
      locale: 'en',
      req: {},
      res: {},
    } as any);
    expect(result.redirect.destination).toBe('/');
  });
});
