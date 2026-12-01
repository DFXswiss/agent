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
  readonly labelDevices: ReturnType<typeof vi.fn<(context: TasksContext, org: string) => Promise<void>>>;
  readonly ensureNames: ReturnType<typeof vi.fn<(context: TasksContext, org: string) => Promise<void>>>;
  readonly devices: ImportControl;
  readonly orgNames: ImportControl;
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
  const modules = {
    labelDevices: vi.fn(async (_context: TasksContext, _org: string) => undefined),
    ensureNames: vi.fn(async (_context: TasksContext, _org: string) => undefined),
    devices: importControl(),
    orgNames: importControl(),
  };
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
  vi.doUnmock('../../src/core/org/device-names');
  vi.doUnmock('../../src/core/org/orgname');
});

describe('layout deferred naming imports', () => {
  it.each(['device', 'organization'] as const)(
    'drops deferred naming success and failure callbacks after leaving the organization scope (%s rejects)',
    async (failed) => {
      const graph = await loadGraph();
      const modules = mockNamingModules();
      const { harness, org } = await renderOnboarded(graph);
      await screen.findByTestId('settings.page');
      await act(async () => harness.router.navigate(`/o/${org}`));
      await Promise.all([modules.devices.requested.promise, modules.orgNames.requested.promise]);
      await act(async () => harness.router.navigate('/settings'));
      await screen.findByTestId('settings.page');
      const rejected = failed === 'device' ? modules.devices : modules.orgNames;
      const successful = failed === 'device' ? modules.orgNames : modules.devices;
      await act(async () => {
        rejected.release.reject(new Error(`late ${failed} naming module failure`));
        successful.release.resolve(undefined);
        await Promise.all([rejected.finished.promise, successful.finished.promise]);
        await vi.dynamicImportSettled();
      });
      expect(modules.labelDevices).not.toHaveBeenCalled();
      expect(modules.ensureNames).not.toHaveBeenCalled();
      expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
    },
  );

  it.each(['device', 'organization'] as const)(
    'keeps the independent naming job when the %s naming module rejects',
    async (failed) => {
      const graph = await loadGraph();
      const modules = mockNamingModules();
      const { harness, org } = await renderOnboarded(graph);
      await screen.findByTestId('settings.page');
      await act(async () => harness.router.navigate(`/o/${org}`));
      await Promise.all([modules.devices.requested.promise, modules.orgNames.requested.promise]);
      const rejected = failed === 'device' ? modules.devices : modules.orgNames;
      const successful = failed === 'device' ? modules.orgNames : modules.devices;
      const successfulJob = failed === 'device' ? modules.ensureNames : modules.labelDevices;
      const rejectedJob = failed === 'device' ? modules.labelDevices : modules.ensureNames;
      await act(async () => {
        rejected.release.reject(new Error(`${failed} naming module unavailable`));
        successful.release.resolve(undefined);
        await Promise.all([rejected.finished.promise, successful.finished.promise]);
        await vi.dynamicImportSettled();
      });
      await waitFor(() => expect(successfulJob).toHaveBeenCalledTimes(1));
      expect(rejectedJob).not.toHaveBeenCalled();
      expect(screen.getByTestId('shell.naming.failed')).toHaveTextContent('Names could not be loaded.');
      expect(screen.getByTestId('shell.naming.reload')).toHaveTextContent('Reload');
      const [context, calledOrg] = successfulJob.mock.calls[0]!;
      expect(context.store).toBe(harness.app.store);
      expect(calledOrg).toBe(org);
      await act(async () => harness.router.navigate('/settings'));
      await screen.findByTestId('settings.page');
      expect(screen.queryByTestId('shell.naming.failed')).toBeNull();
    },
  );
});
