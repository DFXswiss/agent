import { cleanup, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

let activeView: { unmount(): void } | null = null;
const nativeMatchMedia = window.matchMedia;

function installViewport(width: number): void {
  window.matchMedia = vi.fn(
    (query: string) =>
      ({
        matches:
          query === '(min-width: 768px)' ? width >= 768 : query === '(min-width: 1024px)' ? width >= 1024 : false,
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

function observeNavigationModules() {
  const sidebar = vi.fn();
  const bottom = vi.fn();
  // This unit only observes which lazy module factory runs; the production chunks and their refusal path are exercised
  // by e2e/devices/lazy-unavailable.spec.ts.
  vi.doMock('../../src/ui/shell/Sidebar', () => {
    sidebar();
    return {
      Sidebar: () => <aside data-testid="shell.sidebar.imported" />,
    } satisfies typeof import('../../src/ui/shell/Sidebar');
  });
  vi.doMock('../../src/ui/responsive/BottomNav', () => {
    bottom();
    return {
      BottomNav: () => <nav data-testid="shell.bottom.imported" />,
      BAR_IDS: ['home', 'tasks', 'monitoring'],
    } satisfies typeof import('../../src/ui/responsive/BottomNav');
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

async function renderOnboarded(graph: Awaited<ReturnType<typeof loadGraph>>, organization = true) {
  const harness = await graph.renderApp('/security', {}, async (made) => {
    const invite = made.hub.addInvite();
    const registration = await graph.register(made.app.anon, made.auth, invite);
    const login = await graph.signIn({ anon: made.app.anon, credentials: made.auth, origin: graph.ORIGIN });
    await made.app.begin(login);
    await made.app.unlock(registration.identity);
    if (!organization) return;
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
    { viewport: 'phone', width: 412, imported: 'bottom' as const },
    { viewport: 'tablet', width: 820, imported: null },
    { viewport: 'desktop', width: 1280, imported: 'sidebar' as const },
  ])('imports only the $viewport navigation and keeps the current route', async ({ width, imported }) => {
    installViewport(width);
    const imports = observeNavigationModules();
    const graph = await loadGraph();
    const harness = await renderOnboarded(graph);

    expect(await screen.findByTestId('security.screen')).toBeVisible();
    expect(harness.router.state.location.pathname).toBe('/security');
    if (imported === null) {
      expect(await screen.findByTestId('shell.nav')).toBeVisible();
    } else {
      expect(await screen.findByTestId(`shell.${imported}.imported`)).toBeVisible();
    }
    expect(imports.bottom).toHaveBeenCalledTimes(imported === 'bottom' ? 1 : 0);
    expect(imports.sidebar).toHaveBeenCalledTimes(imported === 'sidebar' ? 1 : 0);
    expect(screen.queryByTestId('shell.navigation.bottom.failed')).toBeNull();
    expect(screen.queryByTestId('shell.navigation.sidebar.failed')).toBeNull();
    expect(screen.queryByTestId('shell.bottom')).toBeNull();
    expect(screen.queryByTestId('shell.sidebar')).toBeNull();
  });

  it('does not mount the failed bottom-navigation boundary without an active organization', async () => {
    installViewport(412);
    const bottom = vi.fn();
    vi.doMock('../../src/ui/responsive/BottomNav', () => {
      bottom();
      throw new TypeError('Failed to fetch dynamically imported module: https://hub.example/assets/bottom.js');
    });
    const graph = await loadGraph();
    const harness = await renderOnboarded(graph, false);

    expect(await screen.findByTestId('security.screen')).toBeVisible();
    expect(harness.app.store.getState().session.activeOrg).toBeNull();
    expect(bottom).not.toHaveBeenCalled();
    expect(screen.queryByTestId('shell.navigation.bottom.failed')).toBeNull();
  });
});
