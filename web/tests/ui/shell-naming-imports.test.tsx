import { act, cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TasksContext } from '../../src/core/tasks/pull';

interface Deferred<T> {
  readonly promise: Promise<T>;
  readonly resolve: (value: T) => void;
  readonly reject: (reason: unknown) => void;
}

interface ImportControl {
  readonly release: Deferred<void>;
  readonly requested: Deferred<void>;
  readonly finished: Deferred<void>;
}

interface NamingModules {
  readonly ensureOwnName: ReturnType<
    typeof vi.fn<(context: TasksContext, org: string, orgs: readonly string[]) => Promise<unknown>>
  >;
  readonly labelDevices: ReturnType<typeof vi.fn<(context: TasksContext, org: string) => Promise<void>>>;
  readonly ensureNames: ReturnType<
    typeof vi.fn<(context: TasksContext, org: string, mode?: 'all' | 'default-workgroup') => Promise<void>>
  >;
  readonly ownName: ImportControl;
  readonly devices: ImportControl;
  readonly orgNames: ImportControl;
  readonly ownNameResult: Deferred<unknown>;
}

let activeView: { unmount(): void } | null = null;

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function importControl(): ImportControl {
  return { release: deferred<void>(), requested: deferred<void>(), finished: deferred<void>() };
}

function mockNamingModules(): NamingModules {
  const ownNameResult = deferred<unknown>();
  const modules = {
    ensureOwnName: vi.fn((_context: TasksContext, _org: string, _orgs: readonly string[]) => ownNameResult.promise),
    labelDevices: vi.fn(async (_context: TasksContext, _org: string) => undefined),
    ensureNames: vi.fn(async (_context: TasksContext, _org: string, _mode?: 'all' | 'default-workgroup') => undefined),
    ownName: importControl(),
    devices: importControl(),
    orgNames: importControl(),
    ownNameResult,
  };
  vi.doMock('../../src/core/account/own-name', async (original) => {
    modules.ownName.requested.resolve(undefined);
    try {
      await modules.ownName.release.promise;
      const actual = await original<typeof import('../../src/core/account/own-name')>();
      return { ...actual, ensureOwnNameOnce: modules.ensureOwnName };
    } finally {
      modules.ownName.finished.resolve(undefined);
    }
  });
  vi.doMock('../../src/core/org/device-names', async (original) => {
    modules.devices.requested.resolve(undefined);
    try {
      await modules.devices.release.promise;
      const actual = await original<typeof import('../../src/core/org/device-names')>();
      return { ...actual, labelUnnamedDevicesOnce: modules.labelDevices };
    } finally {
      modules.devices.finished.resolve(undefined);
    }
  });
  vi.doMock('../../src/core/org/orgname', async (original) => {
    modules.orgNames.requested.resolve(undefined);
    try {
      await modules.orgNames.release.promise;
      const actual = await original<typeof import('../../src/core/org/orgname')>();
      return { ...actual, ensureNamesOnce: modules.ensureNames };
    } finally {
      modules.orgNames.finished.resolve(undefined);
    }
  });
  return modules;
}

async function loadGraph() {
  const [{ renderApp }, { register }, { signIn }, { preparePrivateOrg }, { ORIGIN }] = await Promise.all([
    import('./harness'),
    import('../../src/core/account/register'),
    import('../../src/core/account/login'),
    import('../../src/core/account/genesis'),
    import('../core/account/hub'),
  ]);
  return { renderApp, register, signIn, preparePrivateOrg, ORIGIN };
}

async function renderOnboarded(graph: Awaited<ReturnType<typeof loadGraph>>) {
  let org = '';
  const harness = await graph.renderApp('/settings', {}, async (made) => {
    const invite = made.hub.addInvite();
    const registration = await graph.register(made.app.anon, made.auth, invite);
    const login = await graph.signIn({ anon: made.app.anon, credentials: made.auth, origin: graph.ORIGIN });
    await made.app.begin(login);
    await made.app.unlock(registration.identity);
    const prepared = await graph.preparePrivateOrg({
      userId: registration.userId,
      identity: registration.identity,
      displayName: 'Ada',
      locale: 'en',
      platformInviteId: await made.hub.idOf(invite),
    });
    await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
    await made.app.installOrg(prepared);
    org = prepared.org;
  });
  activeView = harness.view;
  return { harness, org };
}

beforeEach(() => {
  vi.resetModules();
});

afterEach(() => {
  activeView?.unmount();
  activeView = null;
  cleanup();
  vi.doUnmock('../../src/core/account/own-name');
  vi.doUnmock('../../src/core/org/device-names');
  vi.doUnmock('../../src/core/org/orgname');
});

describe('layout deferred naming imports', () => {
  it('drops successful naming module arrivals after leaving the organization scope', async () => {
    const graph = await loadGraph();
    const modules = mockNamingModules();
    const { harness, org } = await renderOnboarded(graph);
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}`));
    await Promise.all([
      modules.ownName.requested.promise,
      modules.devices.requested.promise,
      modules.orgNames.requested.promise,
    ]);
    await act(async () => harness.router.navigate('/settings'));
    await screen.findByTestId('settings.page');
    await act(async () => {
      modules.ownName.release.resolve(undefined);
      modules.devices.release.resolve(undefined);
      modules.orgNames.release.resolve(undefined);
      await Promise.all([
        modules.ownName.finished.promise,
        modules.devices.finished.promise,
        modules.orgNames.finished.promise,
      ]);
      await vi.dynamicImportSettled();
    });
    expect(modules.ensureOwnName).not.toHaveBeenCalled();
    expect(modules.labelDevices).not.toHaveBeenCalled();
    expect(modules.ensureNames).not.toHaveBeenCalled();
    expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
  });

  it.each(['own name', 'device', 'organization'] as const)(
    'drops deferred naming success and failure callbacks after leaving the organization scope (%s rejects)',
    async (failed) => {
      const graph = await loadGraph();
      const modules = mockNamingModules();
      const { harness, org } = await renderOnboarded(graph);
      await screen.findByTestId('settings.page');
      await act(async () => harness.router.navigate(`/o/${org}`));
      await Promise.all([
        modules.ownName.requested.promise,
        modules.devices.requested.promise,
        modules.orgNames.requested.promise,
      ]);
      await act(async () => harness.router.navigate('/settings'));
      await screen.findByTestId('settings.page');
      const controls = {
        'own name': modules.ownName,
        device: modules.devices,
        organization: modules.orgNames,
      };
      await act(async () => {
        controls[failed].release.reject(new Error(`late ${failed} naming module failure`));
        Object.entries(controls)
          .filter(([name]) => name !== failed)
          .forEach(([, control]) => control.release.resolve(undefined));
        await Promise.all(Object.values(controls).map((control) => control.finished.promise));
        await vi.dynamicImportSettled();
      });
      expect(modules.ensureOwnName).not.toHaveBeenCalled();
      expect(modules.labelDevices).not.toHaveBeenCalled();
      expect(modules.ensureNames).not.toHaveBeenCalled();
      expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
    },
  );

  it.each(['own name', 'device', 'organization'] as const)(
    'keeps the independent naming job when the %s naming module rejects',
    async (failed) => {
      const graph = await loadGraph();
      const modules = mockNamingModules();
      const { harness, org } = await renderOnboarded(graph);
      await screen.findByTestId('settings.page');
      await act(async () => harness.router.navigate(`/o/${org}`));
      await Promise.all([
        modules.ownName.requested.promise,
        modules.devices.requested.promise,
        modules.orgNames.requested.promise,
      ]);
      const controls = {
        'own name': modules.ownName,
        device: modules.devices,
        organization: modules.orgNames,
      };
      await act(async () => {
        controls[failed].release.reject(new Error(`${failed} naming module unavailable`));
        Object.entries(controls)
          .filter(([name]) => name !== failed)
          .forEach(([, control]) => control.release.resolve(undefined));
        modules.ownNameResult.resolve(undefined);
        await Promise.all(Object.values(controls).map((control) => control.finished.promise));
        await vi.dynamicImportSettled();
      });
      const jobs = {
        'own name': modules.ensureOwnName,
        device: modules.labelDevices,
        organization: modules.ensureNames,
      };
      await waitFor(() => {
        for (const [name, job] of Object.entries(jobs)) {
          expect(job).toHaveBeenCalledTimes(name === failed ? 0 : 1);
        }
      });
      expect(screen.getByTestId('shell.naming.failed')).toHaveTextContent('Names could not be loaded.');
      expect(screen.getByTestId('shell.naming.reload')).toHaveTextContent('Reload');
      if (failed !== 'own name') {
        const [context, calledOrg, organizations] = modules.ensureOwnName.mock.calls[0]!;
        expect(context.store).toBe(harness.app.store);
        expect(calledOrg).toBe(org);
        expect(organizations).toEqual([org]);
      }
      for (const job of [modules.labelDevices, modules.ensureNames]) {
        if (job.mock.calls.length === 0) continue;
        const [context, calledOrg] = job.mock.calls[0]!;
        expect(context.store).toBe(harness.app.store);
        expect(calledOrg).toBe(org);
      }
      if (failed === 'own name') {
        expect(modules.ensureNames.mock.calls[0]?.[2]).toBe('default-workgroup');
      }
      await act(async () => harness.router.navigate('/settings'));
      await screen.findByTestId('settings.page');
      expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
    },
  );

  it.each([
    { ownName: 'written' as const, mode: undefined, reports: false },
    { ownName: 'failed' as const, mode: 'default-workgroup' as const, reports: true },
  ])('starts the $ownName organization-naming path only after own-name propagation', async (outcome) => {
    const graph = await loadGraph();
    const modules = mockNamingModules();
    const { harness, org } = await renderOnboarded(graph);
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}`));
    await Promise.all([
      modules.ownName.requested.promise,
      modules.devices.requested.promise,
      modules.orgNames.requested.promise,
    ]);
    await act(async () => {
      modules.ownName.release.resolve(undefined);
      modules.devices.release.resolve(undefined);
      modules.orgNames.release.resolve(undefined);
      await Promise.all([
        modules.ownName.finished.promise,
        modules.devices.finished.promise,
        modules.orgNames.finished.promise,
      ]);
      await vi.dynamicImportSettled();
    });
    await waitFor(() => {
      expect(modules.ensureOwnName).toHaveBeenCalledTimes(1);
      expect(modules.labelDevices).toHaveBeenCalledTimes(1);
    });
    expect(modules.ensureNames).not.toHaveBeenCalled();
    await act(async () => {
      modules.ownNameResult.resolve(outcome.ownName);
      await modules.ownNameResult.promise;
    });
    await waitFor(() => expect(modules.ensureNames).toHaveBeenCalledTimes(1));
    const [context, calledOrg, mode] = modules.ensureNames.mock.calls[0]!;
    expect(context.store).toBe(harness.app.store);
    expect(calledOrg).toBe(org);
    expect(mode).toBe(outcome.mode);
    if (outcome.reports) expect(screen.getByTestId('shell.naming.failed')).toBeInTheDocument();
    else expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
  });

  it('drops the deferred organization fallback and warning after the store generation changes', async () => {
    const graph = await loadGraph();
    const modules = mockNamingModules();
    const { harness, org } = await renderOnboarded(graph);
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}`));
    await Promise.all([
      modules.ownName.requested.promise,
      modules.devices.requested.promise,
      modules.orgNames.requested.promise,
    ]);
    await act(async () => {
      modules.ownName.release.resolve(undefined);
      modules.devices.release.resolve(undefined);
      modules.orgNames.release.resolve(undefined);
      await Promise.all([
        modules.ownName.finished.promise,
        modules.devices.finished.promise,
        modules.orgNames.finished.promise,
      ]);
      await vi.dynamicImportSettled();
    });
    await waitFor(() => expect(modules.ensureOwnName).toHaveBeenCalledTimes(1));
    expect(modules.ensureNames).not.toHaveBeenCalled();

    const generation = harness.app.store.generation;
    await act(async () => {
      // Settle the old callback after reset but before this act flush gives React a chance to run the effect cleanup.
      harness.app.store.reset();
      expect(harness.app.store.generation).toBe(generation + 1);
      modules.ownNameResult.resolve('failed');
      await modules.ownNameResult.promise;
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(modules.ensureNames).not.toHaveBeenCalled();
    expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
  });

  it('abandons organization naming while own-name propagation is still pending', async () => {
    const graph = await loadGraph();
    const modules = mockNamingModules();
    const { harness, org } = await renderOnboarded(graph);
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}`));
    await Promise.all([
      modules.ownName.requested.promise,
      modules.devices.requested.promise,
      modules.orgNames.requested.promise,
    ]);
    await act(async () => {
      modules.ownName.release.resolve(undefined);
      modules.devices.release.resolve(undefined);
      modules.orgNames.release.resolve(undefined);
      await Promise.all([
        modules.ownName.finished.promise,
        modules.devices.finished.promise,
        modules.orgNames.finished.promise,
      ]);
      await vi.dynamicImportSettled();
    });
    await waitFor(() => expect(modules.ensureOwnName).toHaveBeenCalledTimes(1));
    expect(modules.ensureNames).not.toHaveBeenCalled();
    await act(async () => harness.router.navigate('/settings'));
    await screen.findByTestId('settings.page');
    await act(async () => {
      modules.ownNameResult.reject(new Error('late own-name propagation failure'));
      await modules.ownNameResult.promise.catch(() => undefined);
    });
    expect(modules.ensureNames).not.toHaveBeenCalled();
    expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
  });
});
