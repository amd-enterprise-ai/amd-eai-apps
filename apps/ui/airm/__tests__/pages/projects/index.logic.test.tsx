// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { fireEvent, render, screen } from '@testing-library/react';
import type React from 'react';

import ProjectsPage, { getServerSideProps } from '@/pages/projects';

const mockUseQuery = vi.fn();
const mockUseAccessControl = vi.fn();
const mockGetServerSession = vi.fn();
const mockServerSideTranslations = vi.fn();
const mockGetProjects = vi.fn();
const mockGetClusters = vi.fn();
const mockOnOpen = vi.fn();
const mockOnOpenChange = vi.fn();
const mockRefreshProjects = vi.fn();
const mockRefreshClusters = vi.fn();
const mockT = vi.fn((key: string, params?: Record<string, string>) =>
  params?.name ? `${key}:${params.name}` : key,
);

let latestToolbarProps: any;
let latestAccordionProps: any;
let latestProjectTableProps: any;
let latestCreateProjectModalProps: any;

vi.mock('next-i18next', () => ({
  useTranslation: () => ({
    t: mockT,
  }),
}));

vi.mock('next-auth', () => ({
  getServerSession: (...args: unknown[]) => mockGetServerSession(...args),
}));

vi.mock('next-i18next/serverSideTranslations', () => ({
  serverSideTranslations: (...args: unknown[]) =>
    mockServerSideTranslations(...args),
}));

vi.mock('@/services/server', () => ({
  getProjects: (...args: unknown[]) => mockGetProjects(...args),
  getClusters: (...args: unknown[]) => mockGetClusters(...args),
}));

vi.mock('@/hooks/useAccessControl', () => ({
  useAccessControl: () => mockUseAccessControl(),
}));

vi.mock('@amdenterpriseai/hooks', () => ({
  useOverlayState: () => ({
    isOpen: false,
    onOpen: mockOnOpen,
    onOpenChange: mockOnOpenChange,
  }),
}));

vi.mock('@tanstack/react-query', async (importOriginal) => {
  const actual = (await importOriginal()) as any;
  return {
    ...actual,
    useQuery: (cfg: any) => mockUseQuery(cfg),
  };
});

vi.mock('@/components/features/projects', () => ({
  ProjectTable: (props: any) => {
    latestProjectTableProps = props;
    return <div>project-table:{props.projects.length}</div>;
  },
}));

vi.mock('@/components/features/projects/CreateProjectModal', () => ({
  default: (props: { onProjectCreate: () => void; projects: unknown[] }) => {
    latestCreateProjectModalProps = props;
    return (
      <button onClick={props.onProjectCreate}>create-project-success</button>
    );
  },
}));

vi.mock('@amdenterpriseai/components', () => ({
  Accordion: ({ children, defaultSelectedKeys }: any) => {
    latestAccordionProps = { defaultSelectedKeys };
    return <div>{children}</div>;
  },
  AccordionItem: ({ title, children }: any) => (
    <div>
      <div>{title}</div>
      {children}
    </div>
  ),
  ActionButton: ({ children, onPress, 'aria-label': label }: any) => (
    <button aria-label={label} onClick={onPress}>
      {children}
    </button>
  ),
  ActionsToolbar: (props: any) => {
    latestToolbarProps = props;
    return (
      <div>
        <button onClick={() => props.onFilterChange({ search: ['none'] })}>
          apply-empty-filter
        </button>
        <button onClick={() => props.onRefresh()}>refresh-all</button>
        <button
          onClick={() =>
            props.onFilterChange({
              search: ['proj-1'],
              cluster: ['c1'],
              status: ['READY'],
            })
          }
        >
          apply-all-filters
        </button>
        {props.endContent}
      </div>
    );
  },
  AirmDocsPage: { PROJECTS: 'PROJECTS' },
  airmDocumentationMapping: { PROJECTS: [] },
  cn: () => 'cn',
  RelevantDocs: () => <div>docs</div>,
}));

const clusters = [
  {
    id: 'c1',
    name: 'healthy-cluster',
    status: 'healthy',
    lastHeartbeatAt: '2026-01-01T00:00:00Z',
  },
  {
    id: 'c2',
    name: 'down-cluster',
    status: 'unhealthy',
    lastHeartbeatAt: '2026-01-01T00:00:00Z',
  },
];

const projects = [
  { id: 'p1', name: 'proj-1', clusterId: 'c1', status: 'READY' },
  { id: 'p2', name: 'proj-2', clusterId: 'c2', status: 'READY' },
  { id: 'p3', name: 'proj-3', clusterId: undefined, status: 'READY' },
  { id: 'p4', name: 'proj-4', clusterId: 'missing-cluster', status: 'READY' },
];

describe('projects index logic coverage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockT.mockImplementation((key: string, params?: Record<string, string>) =>
      params?.name ? `${key}:${params.name}` : key,
    );
    latestToolbarProps = undefined;
    latestAccordionProps = undefined;
    latestProjectTableProps = undefined;
    latestCreateProjectModalProps = undefined;
    mockUseAccessControl.mockReturnValue({ isAdministrator: true });
    mockUseQuery.mockImplementation((cfg: any) => {
      if (cfg.queryKey?.[0] === 'projects') {
        return {
          data: { data: projects },
          isFetching: false,
          refetch: mockRefreshProjects,
          dataUpdatedAt: 2,
        };
      }
      return {
        data: { data: clusters },
        isFetching: false,
        refetch: mockRefreshClusters,
        dataUpdatedAt: 1,
      };
    });
  });

  it('groups projects by cluster and skips missing cluster mappings', () => {
    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    expect(screen.getByText('healthy-cluster')).toBeInTheDocument();
    expect(
      screen.getByText('list.clusterUnavailable:down-cluster'),
    ).toBeInTheDocument();
    expect(screen.getAllByText(/project-table:/).length).toBe(2);
    expect(latestAccordionProps.defaultSelectedKeys).toEqual(['c1']);
  });

  it('shows empty filter placeholder when filters remove all entries', () => {
    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    fireEvent.click(screen.getByText('apply-empty-filter'));
    expect(screen.getByText('list.empty.title')).toBeInTheDocument();
    expect(screen.getByText('list.empty.description')).toBeInTheDocument();
  });

  it('refresh action refetches both projects and clusters', () => {
    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    fireEvent.click(screen.getByText('refresh-all'));
    expect(mockRefreshProjects).toHaveBeenCalled();
    expect(mockRefreshClusters).toHaveBeenCalled();
  });

  it('admin action button opens modal and creation callback closes it', () => {
    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    fireEvent.click(screen.getByText('actions.createProject'));
    expect(mockOnOpen).toHaveBeenCalled();
    fireEvent.click(screen.getByText('create-project-success'));
    expect(mockOnOpenChange).toHaveBeenCalled();
  });

  it('non-admin hides create action button', () => {
    mockUseAccessControl.mockReturnValue({ isAdministrator: false });
    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    expect(screen.queryByText('actions.createProject')).not.toBeInTheDocument();
  });

  it('falls back to initial projects when projects payload becomes undefined', () => {
    mockUseQuery.mockImplementation((cfg: any) => {
      if (cfg.queryKey?.[0] === 'projects') {
        let readCount = 0;
        return {
          data: {
            get data() {
              readCount += 1;
              return readCount === 1 ? [] : undefined;
            },
          },
          isFetching: false,
          refetch: mockRefreshProjects,
          dataUpdatedAt: 2,
        };
      }
      return {
        data: { data: clusters },
        isFetching: false,
        refetch: mockRefreshClusters,
        dataUpdatedAt: 1,
      };
    });

    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    expect(latestCreateProjectModalProps.projects).toEqual(projects);
  });

  it('covers null cluster-group guard when cluster block key has no group', () => {
    const originalObjectKeys = Object.keys;
    const keysSpy = vi
      .spyOn(Object, 'keys')
      .mockImplementation((value: object) => {
        const keys = originalObjectKeys(value);
        if (keys.includes('c1') && keys.includes('c2')) {
          return [...keys, 'ghost'];
        }
        return keys;
      });

    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    expect(screen.getAllByText(/project-table:/).length).toBe(2);
    keysSpy.mockRestore();
  });

  it('handles missing clusters payload by returning empty cluster filter options', () => {
    mockUseQuery.mockImplementation((cfg: any) => {
      if (cfg.queryKey?.[0] === 'projects') {
        return {
          data: { data: projects },
          isFetching: false,
          refetch: mockRefreshProjects,
          dataUpdatedAt: 2,
        };
      }
      let readCount = 0;
      return {
        data: {
          get data() {
            readCount += 1;
            return readCount <= 2 ? clusters : undefined;
          },
        },
        isFetching: false,
        refetch: mockRefreshClusters,
        dataUpdatedAt: 1,
      };
    });

    render(
      <ProjectsPage projects={projects as any} clusters={clusters as any} />,
    );
    expect(latestToolbarProps.filterConfig.cluster.fields).toEqual([]);
  });
});

describe('projects index getServerSideProps', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockGetServerSession.mockResolvedValue({ accessToken: 'tok' });
    mockServerSideTranslations.mockResolvedValue({ i18n: true });
    mockGetProjects.mockResolvedValue({ data: [{ id: 'p1' }] });
    mockGetClusters.mockResolvedValue({ data: [{ id: 'c1' }] });
  });

  it('returns props on success', async () => {
    const result = await getServerSideProps({
      req: {},
      res: {},
      locale: 'en',
    } as any);
    expect(mockGetProjects).toHaveBeenCalledWith('tok');
    expect(mockGetClusters).toHaveBeenCalledWith('tok');
    expect(result).toEqual({
      props: {
        i18n: true,
        clusters: [{ id: 'c1' }],
        projects: [{ id: 'p1' }],
      },
    });
  });

  it('redirects on server errors', async () => {
    mockGetProjects.mockRejectedValue(new Error('failed'));
    const result = await getServerSideProps({
      req: {},
      res: {},
      locale: 'en',
    } as any);
    expect(result).toEqual({
      redirect: { destination: '/', permanent: false },
    });
  });

  it('falls back to empty arrays when server data payloads are undefined', async () => {
    mockGetProjects.mockResolvedValue(undefined);
    mockGetClusters.mockResolvedValue(undefined);

    const result = await getServerSideProps({
      req: {},
      res: {},
      locale: 'en',
    } as any);

    expect(result).toEqual({
      props: {
        i18n: true,
        clusters: [],
        projects: [],
      },
    });
  });
});
