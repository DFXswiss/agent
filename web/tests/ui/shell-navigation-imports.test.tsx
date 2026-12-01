import { cleanup, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

let activeView: { unmount(): void } | null = null;
const nativeMatchMedia = window.matchMedia;

function installViewport(width: number): void {
  window.matchMedia = vi.fn(
    (query: string) =>
      ({
        matches:
          query === '(min-width: 768px)'
            ? width >= 768
            : query === '(min-width: 1024px)'
              ? width >= 1024
              : false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(() => true),
      }) as MediaQueryList,
  );
}

function rejectNavigationModules() {
  const sidebar = vi.fn();
  const bottom = vi.fn();
  vi.doMock('../../src/ui/shell/Sidebar', () => {
    sidebar();
    throw new TypeError('Failed to fetch dynamically imported module');
  });
  vi.doMock('../../src/ui/responsive/BottomNav', () => {
    bottom();
    throw new TypeError('Failed to fetch dynamically imported module');
  });
  return { sidebar, bottom };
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
  });
  activeView = harness.view;
  return harness;
}

beforeEach(() => {
  vi.resetModules();
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
});

afterEach(() => {
  activeView?.unmount();
  activeView = null;
  cleanup();
  vi.doUnmock('../../src/ui/shell/Sidebar');
  vi.doUnmock('../../src/ui/responsive/BottomNav');
  vi.restoreAllMocks();
  if (nativeMatchMedia === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
  else window.matchMedia = nativeMatchMedia;
});

describe('layout lazy navigation imports', () => {
  it.each([
    { viewport: 'phone', width: 412, failed: 'bottom' as const },
    { viewport: 'tablet', width: 820, failed: null },
    { viewport: 'desktop', width: 1280, failed: 'sidebar' as const },
  ])('mounts only the $viewport navigation and keeps the route when its chunk rejects', async ({ width, failed }) => {
    installViewport(width);
    const imports = rejectNavigationModules();
    const graph = await loadGraph();
    const harness = await renderOnboarded(graph);

    expect(await screen.findByTestId('settings.page')).toBeVisible();
    expect(harness.router.state.location.pathname).toBe('/settings');
    if (failed === null) {
      expect(await screen.findByTestId('shell.nav')).toBeVisible();
      expect(screen.queryByTestId('shell.navigation.bottom.failed')).toBeNull();
      expect(screen.queryByTestId('shell.navigation.sidebar.failed')).toBeNull();
    } else {
      const status = await screen.findByTestId(`shell.navigation.${failed}.failed`);
      expect(status).toHaveAttribute('role', 'status');
      expect(status).toHaveTextContent('Navigation could not be loaded.');
      expect(screen.getByTestId(`shell.navigation.${failed}.reload`)).toHaveTextContent('Reload');
      expect(screen.getByTestId('settings.page')).toBeVisible();
    }
    expect(imports.bottom).toHaveBeenCalledTimes(failed === 'bottom' ? 1 : 0);
    expect(imports.sidebar).toHaveBeenCalledTimes(failed === 'sidebar' ? 1 : 0);
    expect(screen.queryByTestId('shell.bottom')).toBeNull();
    expect(screen.queryByTestId('shell.sidebar')).toBeNull();
  });
});
