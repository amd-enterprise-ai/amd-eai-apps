// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { getServerSession } from 'next-auth';
import { serverSideTranslations } from 'next-i18next/serverSideTranslations';

import { updateUser } from '@/services/app';
import { getProjects, getUser } from '@/services/server';

import { ClusterStatus } from '@/types/enums/cluster-status';
import { QuotaStatus } from '@/types/enums/quotas';
import { UserRole } from '@amdenterpriseai/types';
import { User, Users, UserWithProjects } from '@/types/users';

import UserPage, { getServerSideProps } from '@/pages/users/[id]';

import wrapper from '@/__tests__/ProviderWrapper';
import '@testing-library/jest-dom';
import { Mock } from 'vitest';

const generateMockUsers = (count: number): UserWithProjects[] => {
  return Array.from({ length: count }, (_, i) => ({
    id: (i + 1).toString(),
    firstName: `FirstName ${i + 1}`,
    lastName: `LastName ${i + 1}`,
    email: `user${i + 1}@amd.com`,
    role: UserRole.PLATFORM_ADMIN,
    projects: [],
  }));
};

const mockUser: UserWithProjects = {
  id: '1',
  firstName: 'first',
  lastName: 'last',
  email: 'test@test.com',
  role: UserRole.PLATFORM_ADMIN,
  projects: [],
};

vi.mock('@/services/app', async (importOriginal) => ({
  ...(await importOriginal()),
  updateUser: vi.fn(),
  deleteUser: vi.fn(),
  assignRoleToUser: vi.fn(),
}));

vi.mock('next-auth', () => ({
  getServerSession: vi.fn(),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: vi.fn(),
}));

vi.mock('@/services/server', () => ({
  getUser: vi.fn(),
  getProjects: vi.fn(),
}));

vi.mock('next/router', () => ({
  useRouter: () => ({
    query: { id: '1' },
    push: vi.fn(),
  }),
}));

describe('user/[id]', () => {
  const mockUpdateUser = updateUser as Mock;

  beforeEach(() => {
    vi.mocked(getServerSession).mockResolvedValue({
      accessToken: 'token-456',
    } as any);
    vi.mocked(serverSideTranslations).mockResolvedValue({
      _nextI18Next: {
        initialI18nStore: {
          en: {
            users: {
              title: 'Users',
            },
          },
        },
      },
      i18n: true,
    } as any);
    vi.mocked(getUser).mockResolvedValue(mockUser as any);
    vi.mocked(getProjects).mockResolvedValue({ data: [] } as any);
  });

  it('should not crash the page', async () => {
    const mockUser = generateMockUsers(1)[0];
    await act(async () => {
      const { container } = render(<UserPage user={mockUser} projects={[]} />, {
        wrapper,
      });
      expect(container).toBeTruthy();
    });
  });

  it('should render user info', async () => {
    const mockUser = generateMockUsers(1)[0];

    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    const firstNameField = screen.queryByText('detail.form.firstName.label');
    const lastNameField = screen.queryByText('detail.form.lastName.label');
    const emailField = screen.queryByText('detail.form.email.label');

    expect(
      (firstNameField?.nextElementSibling?.firstChild as HTMLInputElement)
        ?.value,
    ).toBe('FirstName 1');
    expect(
      (lastNameField?.nextElementSibling?.firstChild as HTMLInputElement)
        ?.value,
    ).toBe('LastName 1');
    expect(
      (emailField?.nextElementSibling?.firstChild as HTMLInputElement)?.value,
    ).toBe('user1@amd.com');
  });

  it('validates firstName length', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.firstName.label'), {
        target: { value: 'a ' },
      });

      const actionButton = screen.getByText('detail.form.actions.submit');
      fireEvent.click(actionButton);
    });

    expect(
      await screen.findByText('detail.form.firstName.validation.length'),
    ).toBeInTheDocument();
  });

  it('validates lastName length', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.lastName.label'), {
        target: { value: 'a ' },
      });

      const actionButton = screen.getByText('detail.form.actions.submit');
      fireEvent.click(actionButton);
    });

    expect(
      await screen.findByText('detail.form.lastName.validation.length'),
    ).toBeInTheDocument();
  });

  it('validates firstName when empty', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.firstName.label'), {
        target: { value: '' },
      });
      fireEvent.click(screen.getByText('detail.form.actions.submit'));
    });

    expect(
      await screen.findByText('detail.form.firstName.validation.length'),
    ).toBeInTheDocument();
  });

  it('validates firstName max length', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.firstName.label'), {
        target: { value: 'a'.repeat(65) },
      });
      fireEvent.click(screen.getByText('detail.form.actions.submit'));
    });

    expect(
      await screen.findByText('detail.form.firstName.validation.length'),
    ).toBeInTheDocument();
  });

  it('validates lastName when empty', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.lastName.label'), {
        target: { value: '' },
      });
      fireEvent.click(screen.getByText('detail.form.actions.submit'));
    });

    expect(
      await screen.findByText('detail.form.lastName.validation.length'),
    ).toBeInTheDocument();
  });

  it('validates lastName max length', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.lastName.label'), {
        target: { value: 'a'.repeat(65) },
      });
      fireEvent.click(screen.getByText('detail.form.actions.submit'));
    });

    expect(
      await screen.findByText('detail.form.lastName.validation.length'),
    ).toBeInTheDocument();
  });

  it('validates email format', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.email.label'), {
        target: { value: 'not-an-email' },
      });
      fireEvent.click(screen.getByText('detail.form.actions.submit'));
    });

    expect(
      await screen.findByText('detail.form.email.validation.format'),
    ).toBeInTheDocument();
  });

  it('calls updateUser on form success (with trimming)', async () => {
    await act(async () => {
      render(<UserPage user={mockUser} projects={[]} />, { wrapper });
    });

    await act(async () => {
      fireEvent.change(screen.getByLabelText('detail.form.firstName.label'), {
        target: { value: 'New First Name  ' },
      });
      fireEvent.change(screen.getByLabelText('detail.form.lastName.label'), {
        target: { value: 'New Last Name ' },
      });
      const actionButton = screen.getByText('detail.form.actions.submit');
      fireEvent.click(actionButton);
    });

    await waitFor(() => {
      expect(mockUpdateUser).toHaveBeenCalledWith(
        {
          id: '1',
          firstName: 'New First Name',
          lastName: 'New Last Name',
        },
        expect.any(Object),
      );
    });
  });

  describe('getServerSideProps', () => {
    it('returns page props and breadcrumb on success', async () => {
      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: '1' },
      } as any);

      expect(getServerSession).toHaveBeenCalled();
      expect(getUser).toHaveBeenCalledWith('1', 'token-456');
      expect(getProjects).toHaveBeenCalledWith('token-456');
      expect(serverSideTranslations).toHaveBeenCalledWith('en', [
        'common',
        'sharedComponents',
        'users',
      ]);
      expect(result).toEqual({
        props: {
          _nextI18Next: {
            initialI18nStore: {
              en: {
                users: { title: 'Users' },
              },
            },
          },
          i18n: true,
          user: mockUser,
          projects: [],
          pageBreadcrumb: [
            { title: 'Users', href: '/users' },
            { title: 'first last' },
          ],
        },
      });
    });

    it('redirects to dashboard when user lookup fails', async () => {
      vi.mocked(getUser).mockRejectedValue(new Error('not found'));

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: '1' },
      } as any);

      expect(result).toEqual({
        redirect: {
          destination: '/',
          permanent: false,
        },
      });
    });

    it('handles missing translation breadcrumb title', async () => {
      vi.mocked(serverSideTranslations).mockResolvedValueOnce({} as any);

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: '1' },
      } as any);

      expect(result).toEqual({
        props: {
          user: mockUser,
          projects: [],
          pageBreadcrumb: [
            { title: undefined, href: '/users' },
            { title: 'first last' },
          ],
        },
      });
    });

    it('builds empty user breadcrumb when first and last names are missing', async () => {
      vi.mocked(getUser).mockResolvedValueOnce({
        ...mockUser,
        firstName: undefined,
        lastName: undefined,
      } as any);

      const result = await getServerSideProps({
        req: {},
        res: {},
        locale: 'en',
        params: { id: '1' },
      } as any);

      expect(result).toEqual({
        props: {
          _nextI18Next: {
            initialI18nStore: {
              en: {
                users: { title: 'Users' },
              },
            },
          },
          i18n: true,
          user: {
            ...mockUser,
            firstName: undefined,
            lastName: undefined,
          },
          projects: [],
          pageBreadcrumb: [{ title: 'Users', href: '/users' }, { title: '' }],
        },
      });
    });

    it.each([
      { firstName: undefined, lastName: 'last', expected: 'last' },
      { firstName: 'first', lastName: undefined, expected: 'first' },
    ])(
      'builds user breadcrumb from the available name ($expected)',
      async ({ firstName, lastName, expected }) => {
        vi.mocked(getUser).mockResolvedValueOnce({
          ...mockUser,
          firstName,
          lastName,
        } as any);

        const result: any = await getServerSideProps({
          req: {},
          res: {},
          locale: 'en',
          params: { id: '1' },
        } as any);

        expect(result.props.pageBreadcrumb[1]).toEqual({ title: expected });
      },
    );
  });
});
