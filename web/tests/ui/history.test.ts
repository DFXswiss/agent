// The router's history with the unique name of an organization (ADR-2813, 06-web.md section 2.4): the browser shows the
// name, the router and every page of it see the ID. In jsdom's own `window.history`.
import { waitFor } from '@testing-library/react';
import type { RouteObject } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Profile } from '../../src/core/org/unique-name';
import { createNamedHistory, settleAddress } from '../../src/ui/history';
import { appRoutes, createAppRouter, screenRoutes } from '../../src/ui/router';
import { withoutLazyScreens } from './lazy-screens';

withoutLazyScreens();

const DFX = '0190f000-0000-7000-8000-000000000001';
const named = (unique_name: string | null, former_names: string[] = []): Profile => ({
  orgs: [{ org_id: DFX, unique_name, former_names }],
});
const shown = () => window.location.pathname + window.location.search + window.location.hash;

const routers: { dispose: () => void }[] = [];
function start(path: string, profile: () => Profile, routes: RouteObject[] = [{ path: '*', element: null }]) {
  window.history.replaceState(null, '', path);
  const router = createAppRouter(routes, profile);
  routers.push(router);
  return router;
}
afterEach(() => {
  for (const router of routers.splice(0)) router.dispose();
  window.history.replaceState(null, '', '/');
});

describe('the history of the router', () => {
  it('starts at the ID for a current and for a former name, and leaves the address alone', () => {
    for (const name of ['dfx', 'dfx-old']) {
      const router = start(`/o/${name}/pulls?a=1#b`, () => named('dfx', ['dfx-old']));
      expect(router.state.location).toMatchObject({ pathname: `/o/${DFX}/pulls`, search: '?a=1', hash: '#b' });
      expect(shown()).toBe(`/o/${name}/pulls?a=1#b`);
    }
  });

  it('shows the name of a pushed and of a replaced location, and keeps its state', async () => {
    const router = start('/settings', () => named('dfx'));
    const before = window.history.length;
    await router.navigate(`/o/${DFX}/pulls?a=1#b`, { state: { from: 'x' } });
    expect(shown()).toBe('/o/dfx/pulls?a=1#b');
    expect(router.state.location.pathname).toBe(`/o/${DFX}/pulls`);
    expect(window.history.length).toBe(before + 1);
    expect(window.history.state).toMatchObject({ usr: { from: 'x' }, key: router.state.location.key, idx: 1 });
    await router.navigate(`/o/${DFX}/tasks`, { replace: true });
    expect(shown()).toBe('/o/dfx/tasks');
    expect(window.history.length).toBe(before + 1);
    expect(window.history.state).toMatchObject({ idx: 1 });
  });

  it('says the ID after back and forward, and brings an older entry up to date in place', async () => {
    let profile = named(null);
    const router = start(`/o/${DFX}/pulls`, () => profile);
    await router.navigate(`/o/${DFX}/tasks`);
    expect(shown()).toBe(`/o/${DFX}/tasks`);
    // the name is set while both entries carry the ID
    profile = named('dfx');
    const length = window.history.length;
    window.history.back();
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${DFX}/pulls`));
    expect(shown()).toBe('/o/dfx/pulls');
    expect(window.history.state).toMatchObject({ idx: 0 });
    window.history.forward();
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${DFX}/tasks`));
    expect(shown()).toBe('/o/dfx/tasks');
    expect(window.history.length).toBe(length);
  });

  it('writes the name into every href, but takes its own locations with the ID', () => {
    const router = start('/', () => named('dfx'));
    expect(router.createHref({ pathname: `/o/${DFX}/t/1`, search: '?tab=chat', hash: '#end' } as never)).toBe(
      '/o/dfx/t/1?tab=chat#end',
    );
    expect(router.encodeLocation(`/o/${DFX}/pulls`).pathname).toBe(`/o/${DFX}/pulls`);
    const history = createNamedHistory(() => named('dfx'));
    expect(history.createHref(`/o/${DFX}`)).toBe('/o/dfx');
    expect(history.createHref({ search: '?a=1' })).toBe('/?a=1');
    expect(history.createURL(`/o/${DFX}`).pathname).toBe(`/o/${DFX}`);
    expect(history.action).toBe('POP');
  });

  it('keeps a name it does not know yet, and everything outside an organization', async () => {
    const router = start('/o/dfx/pulls', () => null);
    expect(router.state.location.pathname).toBe('/o/dfx/pulls');
    await router.navigate(`/support/${DFX}/w`);
    expect(shown()).toBe(`/support/${DFX}/w`);
  });

  it('goes the number of entries it is told', () => {
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => undefined);
    createNamedHistory(() => null).go(-2);
    expect(go).toHaveBeenCalledWith(-2);
  });
});

describe('the address shown', () => {
  it('takes the name in place: the same entry, state, query and fragment', () => {
    window.history.replaceState({ usr: { a: 1 }, key: 'k', idx: 3 }, '', `/o/${DFX}/pulls?a=1#b`);
    const length = window.history.length;
    settleAddress(named('dfx'));
    expect(shown()).toBe('/o/dfx/pulls?a=1#b');
    expect(window.history.state).toEqual({ usr: { a: 1 }, key: 'k', idx: 3 });
    // changed, then removed: the ID again
    settleAddress(named('new', ['dfx']));
    expect(shown()).toBe('/o/new/pulls?a=1#b');
    settleAddress(named(null, ['new', 'dfx']));
    expect(shown()).toBe(`/o/${DFX}/pulls?a=1#b`);
    expect(window.history.length).toBe(length);
  });

  it('is not written when it is right already', () => {
    window.history.replaceState(null, '', '/o/dfx/pulls');
    const replace = vi.spyOn(window.history, 'replaceState');
    settleAddress(named('dfx'));
    settleAddress(null);
    expect(replace).not.toHaveBeenCalled();
  });
});

/** Every registered path below `/o/:org`, its parameters filled in. */
function orgPaths(routes: readonly RouteObject[] = screenRoutes()): string[] {
  return routes.flatMap((route) => [
    ...(route.path?.startsWith('/o/:org') === true ? [route.path] : []),
    ...orgPaths(route.children ?? []),
  ]);
}
const concrete = (path: string, org: string) =>
  path
    .replace(':org', org)
    .replace(/\/\*$/, '')
    .replace(/:[a-z_]+\??/gi, 'x1');

describe('every page of an organization', () => {
  const paths = orgPaths();

  it('is among the registered routes', () => {
    expect(paths).toEqual(expect.arrayContaining(['/o/:org', '/o/:org/pulls', '/o/:org/workgroups']));
  });

  it.each(paths)('%s opens with the name, a former name and the ID as the same page', (path) => {
    const inside = concrete(path, DFX);
    const open = (org: string) => start(concrete(path, org), () => named('dfx', ['dfx-old']), appRoutes());
    const wanted = open(DFX).state.matches.at(-1)?.route.path;
    // a page of its own, never the not-found route
    expect(wanted).not.toBe('*');
    for (const org of ['dfx', 'dfx-old', DFX]) {
      const router = open(org);
      expect(router.state.location.pathname).toBe(inside);
      expect(router.state.matches.at(-1)?.route.path).toBe(wanted);
      expect(router.createHref(router.state.location)).toBe(concrete(path, 'dfx'));
      settleAddress(named('dfx', ['dfx-old']));
      expect(shown()).toBe(concrete(path, 'dfx'));
    }
  });
});
