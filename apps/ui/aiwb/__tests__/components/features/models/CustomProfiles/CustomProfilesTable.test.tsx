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
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CustomProfilesTable } from '@/components/features/models/CustomProfiles/CustomProfilesTable';
import {
  deleteCustomProfile,
  listCustomProfiles,
  type CustomProfileResponse,
} from '@/lib/app/custom-profiles';

import wrapper from '@/__tests__/ProviderWrapper';
import {
  focusManager,
  QueryClient,
  QueryClientProvider,
} from '@tanstack/react-query';

vi.mock('@/lib/app/custom-profiles', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/lib/app/custom-profiles')>();
  return {
    ...actual,
    listCustomProfiles: vi.fn(),
    deleteCustomProfile: vi.fn(),
  };
});

const mockToastError = vi.fn();
// A new toast object on every render, as the real hook returns: an effect that depends on it
// re-runs on each render, so only the component's own guard keeps an error to one toast.
vi.mock('@amdenterpriseai/hooks', async (importOriginal) => ({
  ...(await importOriginal()),
  useSystemToast: () => ({
    toast: { success: vi.fn(), error: mockToastError, info: vi.fn() },
  }),
}));

const mockPush = vi.fn();
vi.mock('next/router', () => ({
  useRouter: () => ({ push: mockPush, query: { project: 'team-alpha' } }),
}));

const mockListCustomProfiles = vi.mocked(listCustomProfiles);
const mockDeleteCustomProfile = vi.mocked(deleteCustomProfile);
const mockOnEditProfile = vi.fn();
const mockOnDeployProfile = vi.fn();

const defaultProfile: CustomProfileResponse = {
  name: 'default',
  displayName: 'Default',
  isDefault: true,
  resourceName: 'llama-3-8b-default',
  createdAt: '2026-07-02T11:04:19Z',
  createdBy: 'onboarding@example.com',
  inUseBy: [],
  status: { state: 'Ready', message: '' },
  profile: {
    metadata: { name: 'default-profile' },
    spec: {
      aimId: 'aim-1',
      metric: 'throughput',
      precision: 'fp8',
      acceleratorModel: 'MI300X',
      acceleratorCount: 8,
      acceleratorType: 'gpu',
    },
  },
};

const namedProfile: CustomProfileResponse = {
  name: 'low-latency-7f3b6c8e',
  displayName: 'Low latency',
  isDefault: false,
  resourceName: 'low-latency-7f3b6c8e',
  createdAt: '2026-07-18T09:22:41Z',
  createdBy: 'user@example.com',
  inUseBy: [],
  status: { state: 'Ready', message: '' },
  profile: {
    metadata: { name: 'low-latency-profile' },
    spec: {
      aimId: 'aim-1',
      metric: 'latency',
      precision: 'bf16',
      acceleratorModel: 'MI325X',
      acceleratorCount: 4,
      acceleratorType: 'gpu',
    },
  },
};

const inUseProfile: CustomProfileResponse = {
  ...namedProfile,
  name: 'in-use-1a2b3c4d',
  displayName: 'In use',
  inUseBy: [{ serviceId: 'svc-1', displayName: 'summarizer-prod' }],
};

const reconcilingProfile: CustomProfileResponse = {
  ...namedProfile,
  name: 'reconciling-9e8d7c6b',
  displayName: 'Still preparing',
  status: { state: 'Pending', message: 'Reconciling' },
};

const props = {
  project: 'team-alpha',
  modelId: 'model-a',
  onEditProfile: mockOnEditProfile,
  onDeployProfile: mockOnDeployProfile,
  isModelDeployable: true,
};

const renderTable = async (overrides: Partial<typeof props> = {}) => {
  await act(async () => {
    render(<CustomProfilesTable {...props} {...overrides} />, { wrapper });
  });
};

const openRowActions = async (rowIndex: number) => {
  const triggers = screen.getAllByLabelText('list.actions.label');
  await act(async () => {
    fireEvent.click(triggers[rowIndex]);
  });
};

beforeEach(() => {
  vi.clearAllMocks();
  mockListCustomProfiles.mockResolvedValue([defaultProfile, namedProfile]);
  mockDeleteCustomProfile.mockResolvedValue();
});

describe('CustomProfilesTable', () => {
  it('renders all six columns', async () => {
    await renderTable();

    await waitFor(() => {
      expect(
        screen.getByText('list.headers.displayName.title'),
      ).toBeInTheDocument();
    });
    for (const column of [
      'accelerator',
      'metric',
      'precision',
      'createdBy',
      'createdAt',
    ]) {
      expect(
        screen.getByText(`list.headers.${column}.title`),
      ).toBeInTheDocument();
    }
  });

  it('lists the profiles for the model', async () => {
    await renderTable();

    await waitFor(() => {
      expect(screen.getByText('Default')).toBeInTheDocument();
    });
    expect(screen.getByText('Low latency')).toBeInTheDocument();
    expect(mockListCustomProfiles).toHaveBeenCalledWith(
      'team-alpha',
      'model-a',
    );
  });

  it('lists Default first even when a named profile has no creation timestamp', async () => {
    mockListCustomProfiles.mockResolvedValue([
      { ...namedProfile, createdAt: null },
      defaultProfile,
    ]);

    await renderTable();

    await waitFor(() => {
      expect(screen.getByText('Default')).toBeInTheDocument();
    });
    const [, ...bodyRows] = screen.getAllByRole('row');
    expect(bodyRows[0]).toHaveTextContent('Default');
    expect(bodyRows[1]).toHaveTextContent('Low latency');
  });

  it('filters profiles by the toolbar search', async () => {
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });

    fireEvent.change(
      screen.getByPlaceholderText('filters.search.placeholder'),
      { target: { value: 'low latency' } },
    );

    await waitFor(() => {
      expect(screen.queryByText('Default')).not.toBeInTheDocument();
    });
    expect(screen.getByText('Low latency')).toBeInTheDocument();
  });

  it('refreshes the profile list from the toolbar', async () => {
    await renderTable();
    await waitFor(() => {
      expect(mockListCustomProfiles).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(
      screen.getByRole('button', { name: 'actions.refresh.title' }),
    );

    await waitFor(() => {
      expect(mockListCustomProfiles).toHaveBeenCalledTimes(2);
    });
  });

  it('renders the accelerator count and model together, and the translated metric', async () => {
    await renderTable();

    await waitFor(() => {
      expect(screen.getByText('8x MI300X')).toBeInTheDocument();
    });
    expect(screen.getByText('4x MI325X')).toBeInTheDocument();
    expect(
      screen.getByText('performanceMetrics.values.throughput'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('performanceMetrics.values.latency'),
    ).toBeInTheDocument();
    expect(screen.getByText('fp8')).toBeInTheDocument();
  });

  it('falls back to a no-data cell when a profile carries no spec', async () => {
    mockListCustomProfiles.mockResolvedValue([
      { ...namedProfile, profile: null, createdBy: null },
    ]);

    await renderTable();

    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });
    expect(screen.queryByText('4x MI325X')).not.toBeInTheDocument();
  });

  it('opens the edit drawer for a saved profile', async () => {
    mockListCustomProfiles.mockResolvedValue([namedProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.edit.label'));
    });

    expect(mockOnEditProfile).toHaveBeenCalledWith(namedProfile.name);
    expect(mockPush).not.toHaveBeenCalled();
  });

  it('sends the Default profile to model settings instead of the drawer', async () => {
    mockListCustomProfiles.mockResolvedValue([defaultProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Default')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.edit.label'));
    });

    expect(mockPush).toHaveBeenCalledWith(
      '/team-alpha/models/custom-models/model-a/edit',
    );
    expect(mockOnEditProfile).not.toHaveBeenCalled();
  });

  it('prevents editing a profile a deployment still references', async () => {
    mockListCustomProfiles.mockResolvedValue([inUseProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('In use')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.edit.label'));
    });

    expect(mockOnEditProfile).not.toHaveBeenCalled();
  });

  it('prevents deleting the Default profile', async () => {
    mockListCustomProfiles.mockResolvedValue([defaultProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Default')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.delete.label'));
    });

    expect(screen.queryByTestId('confirm-button')).not.toBeInTheDocument();
    expect(mockDeleteCustomProfile).not.toHaveBeenCalled();
  });

  it('prevents deleting a profile a deployment still references', async () => {
    mockListCustomProfiles.mockResolvedValue([inUseProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('In use')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.delete.label'));
    });

    expect(screen.queryByTestId('confirm-button')).not.toBeInTheDocument();
    expect(mockDeleteCustomProfile).not.toHaveBeenCalled();
  });

  it('deletes a saved profile once the confirmation is accepted', async () => {
    mockListCustomProfiles.mockResolvedValue([namedProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.delete.label'));
    });
    expect(screen.getByTestId('confirmation-modal')).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByTestId('confirm-button'));
    });

    // The AIMProfileSet resource name the API deletes by, not the display name
    // the row shows.
    expect(mockDeleteCustomProfile).toHaveBeenCalledWith(
      'team-alpha',
      'model-a',
      'low-latency-7f3b6c8e',
    );
  });

  it('starts a deploy on the profile the row belongs to', async () => {
    mockListCustomProfiles.mockResolvedValue([defaultProfile, namedProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });

    await openRowActions(1);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.deploy.label'));
    });

    // The whole profile, so the deploy drawer can show it before its own read
    // of the list has landed.
    expect(mockOnDeployProfile).toHaveBeenCalledWith(namedProfile);
  });

  it('refuses to deploy a profile that has not reconciled', async () => {
    mockListCustomProfiles.mockResolvedValue([reconcilingProfile]);
    await renderTable();
    await waitFor(() => {
      expect(screen.getByText('Still preparing')).toBeInTheDocument();
    });

    await openRowActions(0);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.deploy.label'));
    });

    expect(mockOnDeployProfile).not.toHaveBeenCalled();
  });

  it('refuses to deploy a ready profile of a model that cannot serve it', async () => {
    mockListCustomProfiles.mockResolvedValue([defaultProfile, namedProfile]);
    await renderTable({ isModelDeployable: false });
    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });

    await openRowActions(1);
    await act(async () => {
      fireEvent.click(screen.getByText('actions.deploy.label'));
    });

    expect(mockOnDeployProfile).not.toHaveBeenCalled();
  });

  it('surfaces a load failure as an error toast', async () => {
    mockListCustomProfiles.mockRejectedValue(new Error('upstream down'));

    await renderTable();

    await waitFor(() => {
      expect(mockToastError).toHaveBeenCalledWith('notifications.loadError');
    });
  });

  it('does not repeat the load error when a list that never loaded is refreshed during the same outage', async () => {
    // Failures take time over a real network, so the list is visibly loading between them.
    mockListCustomProfiles.mockImplementation(
      () =>
        new Promise((_, reject) => {
          setTimeout(() => reject(new Error('upstream down')), 50);
        }),
    );
    await renderTable();
    await waitFor(() => {
      expect(mockToastError).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(
      screen.getByRole('button', { name: 'actions.refresh.title' }),
    );
    await waitFor(() => {
      expect(mockListCustomProfiles).toHaveBeenCalledTimes(2);
    });
    // Let the second failure reach the component before counting.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 200));
    });

    expect(mockToastError).toHaveBeenCalledTimes(1);
  });

  it('reports a new outage after the list has loaded once', async () => {
    mockListCustomProfiles
      .mockImplementationOnce(() => Promise.reject(new Error('upstream down')))
      .mockResolvedValueOnce([defaultProfile, namedProfile])
      .mockImplementation(() => Promise.reject(new Error('upstream down')));
    await renderTable();
    await waitFor(() => {
      expect(mockToastError).toHaveBeenCalledTimes(1);
    });
    const refresh = () =>
      fireEvent.click(
        screen.getByRole('button', { name: 'actions.refresh.title' }),
      );

    refresh();
    await waitFor(() => {
      expect(screen.getByText('Low latency')).toBeInTheDocument();
    });
    refresh();

    await waitFor(() => {
      expect(mockToastError).toHaveBeenCalledTimes(2);
    });
  });
});

// Each test advances fake timers by up to ten minutes, which is a few hundred polls and renders;
// a loaded CI runner needs longer than the default test timeout for that.
describe('CustomProfilesTable while a profile settles', {
  timeout: 60_000,
}, () => {
  const REFETCH_MS = 3000;
  const failedProfile: CustomProfileResponse = {
    ...namedProfile,
    name: 'failed-5d4c3b2a',
    displayName: 'Failed',
    status: { state: 'Failed', message: 'Engine rejected the arguments' },
  };
  const readyAgain: CustomProfileResponse = {
    ...reconcilingProfile,
    status: { state: 'Ready', message: '' },
  };
  // Each poll settles its promise before the next timer fires, so advancing one interval at
  // a time sees exactly one more load per interval.
  const advance = async (ms: number) => {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  };

  // A refetch the table did not schedule itself, as a save elsewhere invalidating the list
  // causes. Returning focus to the window is the one such trigger the test can reach.
  const refetchFromOutside = async () => {
    await act(async () => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });
    await advance(0);
  };

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    focusManager.setFocused(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  const withState = (state: string | undefined): CustomProfileResponse => {
    const { status: _status, ...rest } = namedProfile;
    return state === undefined
      ? rest
      : { ...rest, status: { state, message: '' } };
  };

  it.each([
    ['no state yet', ''],
    ['no status at all', undefined],
    ['Pending', 'Pending'],
    ['Progressing', 'Progressing'],
  ])('keeps refreshing a profile with %s', async (_label, state) => {
    mockListCustomProfiles.mockResolvedValue([
      defaultProfile,
      withState(state),
    ]);
    await renderTable();

    await advance(REFETCH_MS);

    expect(mockListCustomProfiles).toHaveBeenCalledTimes(2);
  });

  it.each(['Ready', 'Failed', 'Degraded', 'NotAvailable'])(
    'does not keep refreshing a profile that is %s',
    async (state) => {
      mockListCustomProfiles.mockResolvedValue([
        defaultProfile,
        withState(state),
      ]);
      await renderTable();

      await advance(REFETCH_MS * 3);

      expect(mockListCustomProfiles).toHaveBeenCalledTimes(1);
    },
  );

  it('gives a profile that settles again a fresh budget', async () => {
    let listed: CustomProfileResponse[] = [defaultProfile, reconcilingProfile];
    mockListCustomProfiles.mockImplementation(async () => listed);
    await renderTable();
    await advance(9 * 60 * 1000);
    listed = [defaultProfile, readyAgain];
    await advance(REFETCH_MS);
    await advance(REFETCH_MS * 3);
    const callsWhenReady = mockListCustomProfiles.mock.calls.length;

    listed = [defaultProfile, reconcilingProfile];
    await refetchFromOutside();
    await advance(2 * 60 * 1000);

    // Counted from its first settling it would be past ten minutes and not polled at all.
    expect(mockListCustomProfiles.mock.calls.length).toBeGreaterThan(
      callsWhenReady + 30,
    );
  });

  it('gives the same profile name a fresh budget when the table switches model', async () => {
    // One client for both models, with model B's list already cached from an earlier visit:
    // that cached list is what the poll sees first after the switch.
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    client.setQueryData(
      ['project', 'team-alpha', 'custom-model', 'model-b', 'profiles'],
      [defaultProfile, reconcilingProfile],
    );
    const sharedClient = ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    mockListCustomProfiles.mockResolvedValue([
      defaultProfile,
      reconcilingProfile,
    ]);
    let rerender!: ReturnType<typeof render>['rerender'];
    await act(async () => {
      ({ rerender } = render(<CustomProfilesTable {...props} />, {
        wrapper: sharedClient,
      }));
    });
    await advance(10 * 60 * 1000 + REFETCH_MS);
    await act(async () => {
      rerender(<CustomProfilesTable {...props} modelId="model-b" />);
    });
    await advance(0);
    const callsAfterSwitch = mockListCustomProfiles.mock.calls.length;

    await advance(REFETCH_MS * 2);

    expect(mockListCustomProfiles).toHaveBeenLastCalledWith(
      'team-alpha',
      'model-b',
    );
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsAfterSwitch + 2);
  });

  it('follows a stuck profile again after the user refreshes', async () => {
    mockListCustomProfiles.mockResolvedValue([
      defaultProfile,
      reconcilingProfile,
    ]);
    await renderTable();
    await advance(10 * 60 * 1000 + REFETCH_MS);
    const callsWhenStuck = mockListCustomProfiles.mock.calls.length;

    fireEvent.click(
      screen.getByRole('button', { name: 'actions.refresh.title' }),
    );
    await advance(REFETCH_MS * 2);

    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsWhenStuck + 3);
  });

  it('keeps refreshing while one profile is settling and stops once it is ready', async () => {
    mockListCustomProfiles
      .mockResolvedValueOnce([defaultProfile, reconcilingProfile])
      .mockResolvedValueOnce([defaultProfile, reconcilingProfile])
      .mockResolvedValue([defaultProfile, readyAgain]);
    await renderTable();
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(1);

    await advance(REFETCH_MS);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(2);
    await advance(REFETCH_MS);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(3);

    await advance(REFETCH_MS * 5);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(3);
  });

  it('does not keep refreshing a profile that failed instead of becoming ready', async () => {
    mockListCustomProfiles.mockResolvedValue([defaultProfile, failedProfile]);
    await renderTable();

    await advance(REFETCH_MS * 5);

    expect(mockListCustomProfiles).toHaveBeenCalledTimes(1);
  });

  it('stops refreshing a profile that never settles', async () => {
    mockListCustomProfiles.mockResolvedValue([
      defaultProfile,
      reconcilingProfile,
    ]);
    await renderTable();

    await advance(10 * 60 * 1000);
    const callsAtTheLimit = mockListCustomProfiles.mock.calls.length;
    expect(callsAtTheLimit).toBeGreaterThan(100);

    await advance(REFETCH_MS * 5);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsAtTheLimit);
  });

  it('keeps refreshing for a profile within its budget when a stuck one is listed after it', async () => {
    const stuck = {
      ...reconcilingProfile,
      name: 'stuck-1',
      displayName: 'Stuck',
    };
    const fresh = {
      ...reconcilingProfile,
      name: 'fresh-2',
      displayName: 'Fresh',
    };
    let listed: CustomProfileResponse[] = [defaultProfile, stuck];
    mockListCustomProfiles.mockImplementation(async () => listed);
    await renderTable();
    await advance(10 * 60 * 1000 + REFETCH_MS);

    // The stuck profile is listed last, so only a rule over every profile keeps polling.
    listed = [defaultProfile, fresh, stuck];
    await refetchFromOutside();
    const callsAfterSave = mockListCustomProfiles.mock.calls.length;

    await advance(REFETCH_MS * 2);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsAfterSave + 2);
  });

  it('gives a profile created after another got stuck its own time to settle', async () => {
    const stuck = {
      ...reconcilingProfile,
      name: 'stuck-1',
      displayName: 'Stuck',
    };
    const fresh = {
      ...reconcilingProfile,
      name: 'fresh-2',
      displayName: 'Fresh',
    };
    let listed: CustomProfileResponse[] = [defaultProfile, stuck];
    mockListCustomProfiles.mockImplementation(async () => listed);
    await renderTable();
    await advance(10 * 60 * 1000 + REFETCH_MS);
    const callsWhenStuck = mockListCustomProfiles.mock.calls.length;
    await advance(REFETCH_MS * 3);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsWhenStuck);

    // Saving a profile refreshes the list once; from then on only polling can show it settle.
    listed = [defaultProfile, stuck, fresh];
    await refetchFromOutside();
    const callsAfterSave = mockListCustomProfiles.mock.calls.length;
    expect(callsAfterSave).toBe(callsWhenStuck + 1);

    await advance(REFETCH_MS);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsAfterSave + 1);

    listed = [
      defaultProfile,
      stuck,
      { ...fresh, status: { state: 'Ready', message: '' } },
    ];
    await advance(REFETCH_MS);
    const callsOnceReady = mockListCustomProfiles.mock.calls.length;
    await advance(REFETCH_MS * 3);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(callsOnceReady);
  });

  it('shows one error toast per outage while it keeps refreshing', async () => {
    // A fresh error per failed load, as the network produces, so a repeated toast cannot be
    // told apart from a new outage by error identity.
    const outage = () => Promise.reject(new Error('upstream down'));
    mockListCustomProfiles
      .mockResolvedValueOnce([defaultProfile, reconcilingProfile])
      .mockImplementationOnce(outage)
      .mockImplementationOnce(outage)
      .mockResolvedValueOnce([defaultProfile, reconcilingProfile])
      .mockImplementation(outage);
    await renderTable();

    await advance(REFETCH_MS);
    await advance(REFETCH_MS);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(3);
    expect(mockToastError).toHaveBeenCalledTimes(1);

    await advance(REFETCH_MS);
    expect(mockToastError).toHaveBeenCalledTimes(1);

    await advance(REFETCH_MS);
    await advance(REFETCH_MS);
    expect(mockListCustomProfiles).toHaveBeenCalledTimes(6);
    expect(mockToastError).toHaveBeenCalledTimes(2);
  });
});
