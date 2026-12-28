// U-WEB-ui-costs (ADR-1010 section 6, 06-web.md section 9.3) and U-WEB-ui-ai-value (ADR-1164 section 6, section 9.3a):
// the routes of the cost monitoring belong to the feature `cost_monitoring`, those of the AI value overview to the
// feature `ai_value` - the router leaves each out while the hub has its feature off, either served alone - and the
// navigation entries "Costs" and "AI value" stand right below "Monitoring" in the category "Monitoring and audit", each
// hidden while its feature is off and each the current page on its own sub-pages only.
import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { createI18n } from '../../../src/core/i18n';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import { AI_VALUE, AI_VALUE_ROUTE, COST_MONITORING, COST_ROUTE } from '../../../src/core/work/features';
import { isCurrent, navEntries, useNavState } from '../../../src/ui/nav';
import { servedRoutes } from '../../../src/ui/router';
import { nav } from '../../../src/ui/screens/costs/nav';
import { routes } from '../../../src/ui/screens/costs/routes';
import { CONFIG } from '../../core/account/hub';

const COST_PATHS = [
  '/o/:org/costs',
  '/o/:org/costs/people',
  '/o/:org/costs/people/:user',
  '/o/:org/costs/people/:user/tasks',
  '/o/:org/costs/tasks',
  '/o/:org/costs/models',
  '/o/:org/costs/people/:user/models',
];

const VALUE_PATHS = [
  '/o/:org/costs/value',
  '/o/:org/costs/value/tasks',
  '/o/:org/costs/value/people',
  '/o/:org/costs/value/models',
  '/o/:org/costs/value/assumptions',
  '/o/:org/costs/value/subscriptions',
];

describe('the routes of the cost monitoring and of the AI value overview', () => {
  it('are the pages of each, each of its own feature', () => {
    expect(routes.map((route) => route.path)).toEqual([...COST_PATHS, ...VALUE_PATHS]);
    for (const route of routes)
      expect(route.handle).toBe(VALUE_PATHS.includes(route.path!) ? AI_VALUE_ROUTE : COST_ROUTE);
  });

  it('are served only while the hub has their feature on, either alone', () => {
    const served = (on: readonly string[]) =>
      servedRoutes(routes, (feature) => on.includes(feature)).map((route) => route.path);
    expect(served([COST_MONITORING])).toEqual(COST_PATHS);
    expect(served([AI_VALUE])).toEqual(VALUE_PATHS);
    expect(served([COST_MONITORING, AI_VALUE])).toEqual([...COST_PATHS, ...VALUE_PATHS]);
    expect(served([])).toEqual([]);
  });
});

describe('the navigation entries "Costs" and "AI value"', () => {
  it('stand right below "Monitoring" in their category, each the current page on its own sub-pages only', () => {
    const watch = navEntries().filter((entry) => entry.category === 'watch');
    const ids = watch.map((entry) => entry.id);
    expect(ids.indexOf('costs')).toBe(ids.indexOf('monitoring') + 1);
    expect(ids.indexOf('ai-value')).toBe(ids.indexOf('costs') + 1);
    const [costs, value] = nav;
    expect(costs!.labelKey).toBe('shell.page.costs');
    expect(value!.labelKey).toBe('shell.page.ai-value');
    expect(createI18n('en').t('shell.page.ai-value')).toBe('AI value');
    expect(createI18n('de').t('shell.page.ai-value')).toBe('KI-Gegenwert');
    for (const path of ['/o/x/costs', '/o/x/costs/people/u', '/o/x/costs/people/u/models', '/o/x/costs/tasks']) {
      expect(isCurrent(costs!, path)).toBe(true);
      expect(isCurrent(value!, path)).toBe(false);
    }
    for (const path of ['/o/x/costs/value', '/o/x/costs/value/tasks', '/o/x/costs/value/assumptions']) {
      expect(isCurrent(value!, path)).toBe(true);
      expect(isCurrent(costs!, path)).toBe(false);
    }
  });

  it('show only while the hub has their feature on', () => {
    const store = createStore();
    const view = renderHook(() => useNavState(nav, store).visible.map((item) => item.id));
    expect(view.result.current).toEqual([]);
    act(() => setConfig(store, { ...CONFIG, features: { [COST_MONITORING]: true } } as PlatformConfig));
    expect(view.result.current).toEqual(['costs']);
    act(() => setConfig(store, { ...CONFIG, features: { [AI_VALUE]: true } } as PlatformConfig));
    expect(view.result.current).toEqual(['ai-value']);
    act(() =>
      setConfig(store, { ...CONFIG, features: { [COST_MONITORING]: true, [AI_VALUE]: true } } as PlatformConfig),
    );
    expect(view.result.current).toEqual(['costs', 'ai-value']);
    act(() =>
      setConfig(store, { ...CONFIG, features: { [COST_MONITORING]: false, [AI_VALUE]: false } } as PlatformConfig),
    );
    expect(view.result.current).toEqual([]);
  });
});
