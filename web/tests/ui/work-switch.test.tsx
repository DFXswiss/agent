// U-WEB-ui-work-switch (ADR-906 section 11, work package WM-01): while the hub has work management switched off the
// client shows none of its entry points. The app builds its router with the switches of the hub configuration it runs
// against, and a navigation entry of work management is hidden through the entry's own `hidden`.
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { createStore } from '../../src/core/store';
import { setConfig } from '../../src/core/store/slices/config';
import { WORK_MANAGEMENT, workManagementOff } from '../../src/core/work/features';
import { type NavEntry, useNavState } from '../../src/ui/nav';
import * as router from '../../src/ui/router';
import { App } from '../../src/ui/shell/App';
import { CONFIG, ORIGIN } from '../core/account/hub';
import { makeApp } from './harness';

vi.mock('../../src/ui/router', async (original) => {
  const actual = await original<typeof import('../../src/ui/router')>();
  return { ...actual, appRoutes: vi.fn(actual.appRoutes) };
});

const appRoutes = vi.mocked(router.appRoutes);
const withSwitch = (on: boolean): PlatformConfig => ({ ...CONFIG, features: { [WORK_MANAGEMENT]: on } });

async function start(config: PlatformConfig | undefined) {
  // an address no screen has and no sign-in guards: the not-found screen tells that the router rendered
  window.history.replaceState(null, '', '/nowhere');
  appRoutes.mockClear();
  const made = await makeApp(config === undefined ? {} : { config });
  await made.app.restore();
  const view = render(<App env={{ app: made.app, credentials: made.auth, origin: ORIGIN }} languages={['en']} />);
  await waitFor(() => expect(screen.getByTestId('notfound.title')).toBeInTheDocument());
  expect(appRoutes).toHaveBeenCalledTimes(1);
  const [screens, layouts, enabled] = appRoutes.mock.calls[0]!;
  expect([screens, layouts]).toEqual([undefined, undefined]);
  return { view, enabled: enabled! };
}

describe('the router of the app follows the switches of its hub', () => {
  it('serves the routes of work management while the hub has it on', async () => {
    const { enabled } = await start(withSwitch(true));
    expect(enabled(WORK_MANAGEMENT)).toBe(true);
    expect(enabled('another_feature')).toBe(false);
  });

  it('leaves them out while the hub has it off', async () => {
    const { enabled } = await start(withSwitch(false));
    expect(enabled(WORK_MANAGEMENT)).toBe(false);
  });

  it('leaves them out on an older hub, which names no switch', async () => {
    const { enabled } = await start(undefined);
    expect(enabled(WORK_MANAGEMENT)).toBe(false);
  });

  it('keeps a router it is given', async () => {
    window.history.replaceState(null, '', '/nowhere');
    const made = await makeApp({ config: withSwitch(true) });
    await made.app.restore();
    const given = router.createAppRouter(router.screenRoutes());
    appRoutes.mockClear();
    render(<App env={{ app: made.app, credentials: made.auth, origin: ORIGIN }} languages={['en']} router={given} />);
    await waitFor(() => expect(screen.getByTestId('notfound.title')).toBeInTheDocument());
    expect(appRoutes).not.toHaveBeenCalled();
    given.dispose();
  });
});

describe('a navigation entry of work management', () => {
  const entries: NavEntry[] = [
    { id: 'home', order: 10, to: '/o/:org', labelKey: 'home.nav' },
    { id: 'boards', order: 20, to: '/o/:org/boards', labelKey: 'work.boards', hidden: workManagementOff },
  ];

  it('shows only while the hub has work management on', () => {
    const store = createStore();
    const view = renderHook(() => useNavState(entries, store).visible.map((entry) => entry.id));
    // no configuration yet
    expect(view.result.current).toEqual(['home']);
    act(() => setConfig(store, withSwitch(true)));
    expect(view.result.current).toEqual(['home', 'boards']);
    act(() => setConfig(store, withSwitch(false)));
    expect(view.result.current).toEqual(['home']);
    act(() => setConfig(store, CONFIG));
    expect(view.result.current).toEqual(['home']);
  });
});
