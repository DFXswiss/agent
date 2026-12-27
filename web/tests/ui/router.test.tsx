import { render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, type RouteObject } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { featureCheck, WORK_ROUTE } from '../../src/core/work/features';
import {
  appRoutes,
  createAppRouter,
  PROVIDER_FUTURE,
  ROUTER_FUTURE,
  screenRoutes,
  servedRoutes,
} from '../../src/ui/router';
import { globPatterns } from '../helpers';
import older from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import switchedOff from '../../../contracts/fixtures/api/config.response/valid/features-off.json';
import switchedOn from '../../../contracts/fixtures/api/config.response/valid/features-on.json';

const fixtureScreens = import.meta.glob('../fixtures/registry/screens/*/routes.tsx', { eager: true });
const fixtureLayouts = import.meta.glob('../fixtures/registry/shell/layout.tsx', { eager: true });

function renderAt(path: string, routes: RouteObject[]) {
  const router = createMemoryRouter(routes, { initialEntries: [path], future: ROUTER_FUTURE });
  return render(<RouterProvider router={router} future={PROVIDER_FUTURE} />);
}

describe('router registration (src/ui/screens/<area>/routes.tsx)', () => {
  it('uses the specified globs', () => {
    expect(globPatterns('src/ui/router.tsx')).toEqual(["'./screens/*/routes.tsx'", "'./shell/layout.tsx'"]);
  });

  it('discovers the screens of the packages, among them the not-found screen', () => {
    expect(screenRoutes().map((route) => route.path)).toEqual(
      expect.arrayContaining(['*', '/', '/login', '/invite', '/settings']),
    );
  });

  it('discovers fixture screens with the same glob shape', () => {
    expect(screenRoutes(fixtureScreens).map((route) => route.path)).toEqual(['/demo']);
  });

  it('refuses a routes export that is not a list of routes', () => {
    expect(() => screenRoutes({ './screens/x/routes.tsx': { routes: [1] } })).toThrow('invalid export "routes"');
  });

  it('renders the not-found screen for unknown paths without a layout', () => {
    renderAt('/nowhere', appRoutes(undefined, {}));
    expect(screen.getByTestId('notfound.title')).toHaveTextContent('Page not found');
    expect(screen.queryByTestId('demo.layout')).toBeNull();
  });

  it('wraps every screen in the shell layout when one is registered', () => {
    renderAt(
      '/demo',
      appRoutes(
        { ...fixtureScreens, ...import.meta.glob('../../src/ui/screens/*/routes.tsx', { eager: true }) },
        fixtureLayouts,
      ),
    );
    expect(screen.getByTestId('demo.layout')).toHaveTextContent('demo screen');
  });

  it('shows the generic error page when a screen throws', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const quiet = (event: ErrorEvent) => event.preventDefault();
    window.addEventListener('error', quiet);
    const Broken = () => {
      throw new Error('boom');
    };
    renderAt(
      '/broken',
      appRoutes({ './screens/x/routes.tsx': { routes: [{ path: '/broken', element: <Broken /> }] } }, {}),
    );
    expect(screen.getByTestId('error.title')).toHaveTextContent('Unexpected error');
    expect(screen.getByTestId('error.code')).toHaveTextContent('ui_error');
    window.removeEventListener('error', quiet);
  });

  it('creates a browser router from the discovered routes', () => {
    window.history.replaceState(null, '', '/somewhere');
    const router = createAppRouter();
    expect(router.state.matches.at(-1)?.route.path).toBe('*');
    router.dispose();
  });

  it('reads an organization by its unique name from the profile it is given', () => {
    window.history.replaceState(null, '', '/o/dfx/pulls');
    const router = createAppRouter(undefined, () => ({ orgs: [{ org_id: 'o1', unique_name: 'dfx' }] }));
    expect(router.state.location.pathname).toBe('/o/o1/pulls');
    router.dispose();
  });

  it('creates a browser router from the routes it is given', () => {
    window.history.replaceState(null, '', '/demo');
    const router = createAppRouter(appRoutes(fixtureScreens, {}));
    expect(router.state.matches.at(-1)?.route.path).toBe('/demo');
    router.dispose();
  });
});

describe('a route without an element of its own (servedRoutes)', () => {
  const Page = () => <p data-testid="page">page</p>;
  const own = (route: RouteObject): boolean =>
    route.element != null || route.Component != null || route.lazy !== undefined;
  /** The paths of every route, at every level, that has children but no element of its own. */
  const bare = (routes: readonly RouteObject[]): unknown[] =>
    routes.flatMap((route) =>
      route.children === undefined ? [] : [...(own(route) ? [] : [route.path]), ...bare(route.children)],
    );
  const KAS_PATH = '/subscriptions/access/kas';
  const parents: RouteObject[] = [
    {
      path: KAS_PATH,
      handle: { feature: 'org_subscriptions' },
      children: [{ index: true, element: <Page />, handle: { feature: 'org_kas' } }],
    },
    // an unrelated parent without an element: it stays as long as one child remains
    {
      path: '/group',
      children: [
        { path: 'switched', element: <Page />, handle: { feature: 'org_kas' } },
        { path: 'plain', element: <Page /> },
      ],
    },
    // a parent with an element of its own stays even when all its children were left out
    { path: '/shell', element: <Page />, children: [{ path: 'switched', element: <Page />, handle: WORK_ROUTE }] },
    // a parent registered without children keeps its empty list
    { path: '/empty', children: [] },
  ];
  const served = (on: readonly string[]) => servedRoutes(parents, (feature) => on.includes(feature));
  const shape = (routes: RouteObject[]): unknown[] =>
    routes.map((route) =>
      route.children === undefined ? (route.path ?? 'index') : [route.path, shape(route.children)],
    );

  it('is in the app only the full list of the KAS logins, so the rule changes no other route', () => {
    // every registered route of the app, all features on: the KAS list is the one parent without an element
    expect(bare(screenRoutes())).toEqual([KAS_PATH]);
  });

  it('is left out once all its children are, and stays with one remaining child', () => {
    expect(shape(served(['org_subscriptions']))).toEqual([
      ['/group', ['plain']],
      ['/shell', []],
      ['/empty', []],
    ]);
    expect(shape(served(['org_subscriptions', 'org_kas', 'work_management']))).toEqual([
      [KAS_PATH, ['index']],
      ['/group', ['switched', 'plain']],
      ['/shell', ['switched']],
      ['/empty', []],
    ]);
  });
});

describe('the routes of a feature (ADR-906 section 11)', () => {
  const Board = () => <p data-testid="work.board">board</p>;
  const Sprint = () => <p data-testid="work.sprint">sprint</p>;
  const Plain = () => <p data-testid="plain">plain</p>;
  const work: RouteObject[] = [
    { path: '/o/:org/boards', handle: WORK_ROUTE, element: <Board /> },
    {
      path: '/o/:org/projects',
      element: <Plain />,
      children: [
        { path: 'sprints', handle: WORK_ROUTE, element: <Sprint /> },
        { path: 'members', element: <Plain /> },
      ],
    },
    { path: '/plain', handle: { title: 'no feature' }, element: <Plain /> },
  ];
  const screens = {
    './screens/work/routes.tsx': { routes: work },
    ...import.meta.glob('../../src/ui/screens/notfound/routes.tsx', { eager: true }),
  };
  const paths = (routes: RouteObject[]): unknown[] =>
    routes.map((route) => (route.children === undefined ? route.path : [route.path, paths(route.children)]));

  it('keeps every route while the feature is on', () => {
    const served = servedRoutes(work, featureCheck(switchedOn));
    expect(paths(served)).toEqual(['/o/:org/boards', ['/o/:org/projects', ['sprints', 'members']], '/plain']);
    // a route without children is the registered object itself
    expect(served[0]).toBe(work[0]);
    expect(served[2]).toBe(work[2]);
  });

  it.each([
    ['switched off', switchedOff],
    ['an older hub', older],
    ['no configuration', null],
  ])('leaves the routes of the feature out at every level: %s', (_name, config) => {
    const served = servedRoutes(work, featureCheck(config));
    expect(paths(served)).toEqual([['/o/:org/projects', ['members']], '/plain']);
    // the registered list is not changed
    expect(paths(work)).toEqual(['/o/:org/boards', ['/o/:org/projects', ['sprints', 'members']], '/plain']);
  });

  it('lists every registered route without a check, and the served ones with it', () => {
    expect(screenRoutes(screens).map((route) => route.path)).toEqual([
      '*',
      '/o/:org/boards',
      '/o/:org/projects',
      '/plain',
    ]);
    expect(screenRoutes(screens, featureCheck(switchedOff)).map((route) => route.path)).toEqual([
      '*',
      '/o/:org/projects',
      '/plain',
    ]);
    expect(appRoutes(screens, {})[0]?.children).toHaveLength(4);
    expect(appRoutes(screens, {}, featureCheck(switchedOff))[0]?.children).toHaveLength(3);
  });

  it('shows the screen while the feature is on', () => {
    renderAt('/o/o1/boards', appRoutes(screens, {}, featureCheck(switchedOn)));
    expect(screen.getByTestId('work.board')).toHaveTextContent('board');
  });

  it('shows the not-found screen at the address of a switched-off feature', () => {
    renderAt('/o/o1/boards', appRoutes(screens, {}, featureCheck(switchedOff)));
    expect(screen.getByTestId('notfound.title')).toHaveTextContent('Page not found');
    expect(screen.queryByTestId('work.board')).toBeNull();
  });

  it('shows the not-found screen at a nested address of a switched-off feature, and its sibling still', () => {
    const view = renderAt('/o/o1/projects/sprints', appRoutes(screens, {}, featureCheck(switchedOff)));
    expect(screen.getByTestId('notfound.title')).toBeInTheDocument();
    expect(screen.queryByTestId('work.sprint')).toBeNull();
    view.unmount();
    renderAt('/plain', appRoutes(screens, {}, featureCheck(switchedOff)));
    expect(screen.getByTestId('plain')).toBeInTheDocument();
  });
});
