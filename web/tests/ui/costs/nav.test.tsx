// U-WEB-ui-costs (ADR-1010 section 6, 06-web.md section 9.3): the routes of the cost monitoring belong to the
// feature `cost_monitoring` - the router leaves them out while the hub has it off - and the navigation entry "Costs"
// stands right below "Monitoring" in the category "Monitoring and audit", hidden while the feature is off.
import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import { COST_MONITORING, COST_ROUTE } from '../../../src/core/work/features';
import { isCurrent, navEntries, useNavState } from '../../../src/ui/nav';
import { servedRoutes } from '../../../src/ui/router';
import { nav } from '../../../src/ui/screens/costs/nav';
import { routes } from '../../../src/ui/screens/costs/routes';
import { CONFIG } from '../../core/account/hub';

const PATHS = [
  '/o/:org/costs',
  '/o/:org/costs/people',
  '/o/:org/costs/people/:user',
  '/o/:org/costs/tasks',
  '/o/:org/costs/models',
  '/o/:org/costs/people/:user/models',
];

describe('the routes of the cost monitoring', () => {
  it('are its six pages, each of the feature', () => {
    expect(routes.map((route) => route.path)).toEqual(PATHS);
    for (const route of routes) expect(route.handle).toBe(COST_ROUTE);
  });

  it('are served only while the hub has the feature on', () => {
    expect(servedRoutes(routes, (feature) => feature === COST_MONITORING).map((route) => route.path)).toEqual(PATHS);
    expect(servedRoutes(routes, () => false)).toEqual([]);
  });
});

describe('the navigation entry "Costs"', () => {
  it('stands right below "Monitoring" in its category and is the current page on its sub-pages', () => {
    const watch = navEntries().filter((entry) => entry.category === 'watch');
    const ids = watch.map((entry) => entry.id);
    expect(ids.indexOf('costs')).toBe(ids.indexOf('monitoring') + 1);
    const [entry] = nav;
    expect(entry!.labelKey).toBe('shell.page.costs');
    expect(isCurrent(entry!, '/o/x/costs/people/u')).toBe(true);
  });

  it('shows only while the hub has the feature on', () => {
    const store = createStore();
    const view = renderHook(() => useNavState(nav, store).visible.map((item) => item.id));
    expect(view.result.current).toEqual([]);
    act(() => setConfig(store, { ...CONFIG, features: { [COST_MONITORING]: true } } as PlatformConfig));
    expect(view.result.current).toEqual(['costs']);
    act(() => setConfig(store, { ...CONFIG, features: { [COST_MONITORING]: false } } as PlatformConfig));
    expect(view.result.current).toEqual([]);
  });
});
