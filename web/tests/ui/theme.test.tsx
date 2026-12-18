// U-WEB-ui-theme (06-web.md section 12.3a; ADR-906 section 10, work package WM-04): the look of the person's theme on
// the page. On every hub, whatever its switch `work_management` says (owner decision of 2026-12-18), the document's
// root carries `data-theme` – the person's choice, the device's wish until the hub named one – and the browser's theme
// colour follows; the section "Appearance" of the preferences saves the choice at the hub and shows the hub's answer,
// also with the switch off (owner decisions of 2026-12-18).
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import type { PlatformConfig } from '../../src/core/config/check';
import { createStore } from '../../src/core/store';
import { setTheme } from '../../src/core/store/slices/session';
import { WORK_MANAGEMENT } from '../../src/core/work/features';
import { chartColors, LIGHT, seriesColor, useChartColors } from '../../src/ui/charts/colors';
import { settingsSections, shownSections } from '../../src/ui/registries/settings-sections';
import { section } from '../../src/ui/settings/sections/appearance';
import {
  applyLook,
  DARK_QUERY,
  useAppliedTheme,
  useDeviceDark,
  useLook,
  useRootLook,
} from '../../src/ui/theme/useTheme';
import { CONFIG, HubFailure, ORIGIN } from '../core/account/hub';
import { OwnLook, ownLookShown } from '../../src/ui/theme/ownLook';
import { renderApp } from './harness';

const withSwitch = (on: boolean): PlatformConfig => ({ ...CONFIG, features: { [WORK_MANAGEMENT]: on } });
const ON = withSwitch(true);
const OFF = withSwitch(false);

/** The device's wish for a dark page: a `matchMedia` whose answer a test changes. */
class Device {
  dark = false;
  readonly listeners = new Set<() => void>();
  readonly queries: string[] = [];

  readonly matchMedia = (query: string) => {
    this.queries.push(query);
    return {
      matches: this.dark,
      addEventListener: (_type: string, listener: () => void) => this.listeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => this.listeners.delete(listener),
    } as unknown as MediaQueryList;
  };

  turn(dark: boolean): void {
    this.dark = dark;
    for (const listener of this.listeners) listener();
  }
}

const original = window.matchMedia;
let device: Device;
let meta: HTMLMetaElement;

beforeEach(() => {
  device = new Device();
  window.matchMedia = device.matchMedia;
  meta = document.createElement('meta');
  meta.name = 'theme-color';
  meta.content = '#ffffff';
  document.head.append(meta);
});

afterEach(() => {
  if (original === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
  else window.matchMedia = original;
  meta.remove();
  delete document.documentElement.dataset.theme;
});

const root = () => document.documentElement;

async function preferences(config: PlatformConfig, theme?: string) {
  const harness = await renderApp('/settings/preferences', { config }, async (made) => {
    const registration = await register(made.app.anon, made.auth, made.hub.addInvite());
    if (theme !== undefined) made.hub.users.get(registration.userId)!.settings.theme = theme;
    await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
    await made.app.unlock(registration.identity);
  });
  await screen.findByTestId('settings.page');
  return harness;
}

describe('the look of the device', () => {
  it('asks the device for a dark page and follows a change', () => {
    const view = renderHook(() => useDeviceDark());
    expect(view.result.current).toBe(false);
    expect(device.queries).toContain(DARK_QUERY);
    expect(DARK_QUERY).toBe('(prefers-color-scheme: dark)');
    act(() => device.turn(true));
    expect(view.result.current).toBe(true);
    view.unmount();
    expect(device.listeners.size).toBe(0);
  });

  it('is light in a browser without matchMedia', () => {
    delete (window as { matchMedia?: unknown }).matchMedia;
    const view = renderHook(() => useDeviceDark());
    expect(view.result.current).toBe(false);
    view.unmount();
  });
});

describe('the look to apply', () => {
  it('is the choice, the device until the hub named one, and none before the configuration is read', () => {
    const store = createStore();
    const view = renderHook(({ config }: { config: PlatformConfig | null }) => useLook(config, store), {
      initialProps: { config: ON as PlatformConfig | null },
    });
    expect(view.result.current).toBe('light');
    act(() => device.turn(true));
    expect(view.result.current).toBe('dark');
    act(() => setTheme(store, 'light'));
    expect(view.result.current).toBe('light');
    act(() => setTheme(store, 'system'));
    expect(view.result.current).toBe('dark');
    act(() => device.turn(false));
    act(() => setTheme(store, 'dark'));
    expect(view.result.current).toBe('dark');
    // before the hub's configuration is read nothing is applied
    view.rerender({ config: null });
    expect(view.result.current).toBeNull();
  });

  // owner decision of 2026-12-18: the theme is no part of the switch `work_management`; this fails if it is gated again
  it.each([
    ['switched off', OFF],
    ['from before the switch', CONFIG],
  ])('follows the choice and the device on a hub with work management %s', (_name, config) => {
    const store = createStore();
    const view = renderHook(() => useLook(config, store));
    expect(view.result.current).toBe('light');
    act(() => device.turn(true));
    expect(view.result.current).toBe('dark');
    act(() => setTheme(store, 'light'));
    expect(view.result.current).toBe('light');
    act(() => setTheme(store, 'dark'));
    act(() => device.turn(false));
    expect(view.result.current).toBe('dark');
    act(() => setTheme(store, 'system'));
    expect(view.result.current).toBe('light');
  });

  it('puts the look on the root and into the browser theme colour, and takes it away again', () => {
    applyLook('dark');
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
    applyLook('light');
    expect(root().dataset.theme).toBe('light');
    expect(meta.content).toBe('#ffffff');
    applyLook('dark');
    applyLook(null);
    expect(root().hasAttribute('data-theme')).toBe(false);
    expect(meta.content).toBe('#ffffff');
    // a page without the meta element still gets its look
    meta.remove();
    applyLook('dark');
    expect(root().dataset.theme).toBe('dark');
  });

  it('keeps the document in the look while it changes', () => {
    const store = createStore();
    const view = renderHook(({ config }: { config: PlatformConfig }) => useAppliedTheme(config, store), {
      initialProps: { config: ON },
    });
    expect(root().dataset.theme).toBe('light');
    act(() => setTheme(store, 'dark'));
    expect(root().dataset.theme).toBe('dark');
    // the switch of work management changes nothing of the look
    view.rerender({ config: OFF });
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
  });

  it('tells a part that draws with colours of the stylesheet when the look of the root changes', async () => {
    const view = renderHook(() => useRootLook());
    expect(view.result.current).toBe('');
    act(() => applyLook('dark'));
    await waitFor(() => expect(view.result.current).toBe('dark'));
    act(() => applyLook(null));
    await waitFor(() => expect(view.result.current).toBe(''));
    view.unmount();
  });
});

describe('the colours of a chart', () => {
  const style = (values: Readonly<Record<string, string>>) => ({
    getPropertyValue: (name: string) => values[name] ?? '',
  });

  it('are the chart tokens of the stylesheet, and the light ones where it names none', () => {
    expect(chartColors(style({}))).toEqual(LIGHT);
    const dark = chartColors(
      style({
        '--theme-chart-series-1': ' #7aa7ff ',
        '--theme-chart-series-3': '#34d399',
        '--theme-chart-preview-fill': '#10294f',
        '--theme-chart-preview-text': '#a9cdff',
        '--theme-chart-now': '#f1f5fb',
        '--theme-chart-axis': '#c9d3e1',
        '--theme-chart-grid': 'rgba(255,255,255,0.12)',
      }),
    );
    expect(dark).toEqual({
      series: ['#7aa7ff', LIGHT.series[1], '#34d399', LIGHT.series[3]],
      previewFill: '#10294f',
      previewText: '#a9cdff',
      now: '#f1f5fb',
      axis: '#c9d3e1',
      grid: 'rgba(255,255,255,0.12)',
      line: LIGHT.line,
      label: LIGHT.label,
      hairline: LIGHT.hairline,
    });
    expect(seriesColor(dark, 0)).toBe('#7aa7ff');
    expect(seriesColor(dark, 5)).toBe(LIGHT.series[1]);
    expect(LIGHT.axis).toBe('#000');
    // the line style reads the theme's primary, tertiary text and line tokens (as `calm/LineChart` draws with them)
    const styled = chartColors(
      style({
        '--theme-accent-border-strong': '106 164 255',
        '--theme-text-subtle': '#97a4b8',
        '--theme-border': '#26354d',
      }),
    );
    expect([styled.line, styled.label, styled.hairline]).toEqual([
      ['rgb(106 164 255)', '#97a4b8'],
      '#97a4b8',
      '#26354d',
    ]);
    expect(LIGHT.line).toEqual(['#1e6ef7', '#5f6b7a']);
  });

  it('are read again when the look of the page changes', async () => {
    const computed = vi.spyOn(window, 'getComputedStyle');
    const view = renderHook(() => useChartColors());
    expect(view.result.current).toEqual(LIGHT);
    const first = view.result.current;
    view.rerender();
    expect(view.result.current).toBe(first);
    computed.mockReturnValue(style({ '--theme-chart-now': '#f1f5fb' }) as CSSStyleDeclaration);
    act(() => applyLook('dark'));
    await waitFor(() => expect(view.result.current.now).toBe('#f1f5fb'));
    view.unmount();
  });
});

describe('the app on a hub with work management switched on', () => {
  it('follows the device before the hub named a choice, also before the sign-in', async () => {
    device.dark = true;
    await renderApp('/login', { config: ON });
    await screen.findByTestId('login.page');
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
    act(() => device.turn(false));
    expect(root().dataset.theme).toBe('light');
  });

  it('applies the stored choice of the person, whatever the device asks for', async () => {
    const harness = await preferences(ON, 'dark');
    expect(harness.app.store.getState().session.theme).toBe('dark');
    expect(root().dataset.theme).toBe('dark');
    expect(screen.getByTestId('settings.appearance.theme.dark')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('settings.appearance.theme.system')).toHaveAttribute('aria-pressed', 'false');
  });

  it('registers the section "Appearance" on the preferences, on every hub', async () => {
    expect(section).toMatchObject({
      id: 'appearance',
      page: 'preferences',
      titleKey: 'settings.appearance.title',
    });
    // no feature switch: the theme is no part of work management (owner decision of 2026-12-18)
    expect(section.feature).toBeUndefined();
    expect(settingsSections().map((found) => found.id)).toContain('appearance');
    await preferences(ON);
    const appearance = screen.getByTestId('settings.appearance');
    expect(appearance).toBeVisible();
    // the theme and the language share the card "Interface" (the DFX Work design); the anchor names the theme's part
    expect(screen.getByRole('heading', { level: 2, name: 'Interface' })).toBeInTheDocument();
    expect(document.getElementById('settings-appearance')).toBe(appearance);
    const group = screen.getByRole('group', { name: 'Theme of the interface' });
    expect([...group.querySelectorAll('button')].map((button) => button.textContent)).toEqual([
      'Light',
      'Dark',
      'System',
    ]);
    // nobody chose yet: the hub's value of such a person is "like the device"
    expect(screen.getByTestId('settings.appearance.theme.system')).toHaveAttribute('aria-pressed', 'true');
    expect(root().dataset.theme).toBe('light');
  });

  it('saves the choice at the hub and shows what the hub answered', async () => {
    const harness = await preferences(ON);
    fireEvent.click(screen.getByTestId('settings.appearance.theme.dark'));
    expect(await screen.findByTestId('settings.appearance.saved')).toHaveTextContent('Saved');
    expect(screen.getByTestId('settings.appearance.theme.dark')).toHaveAttribute('aria-pressed', 'true');
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
    const stored = [...harness.hub.users.values()][0]!.settings;
    expect(stored).toEqual({ model_access: 'auto', model_id: null, locale: 'en', theme: 'dark' });
    // back to the device, which asks for a light page
    fireEvent.click(screen.getByTestId('settings.appearance.theme.system'));
    await waitFor(() => expect(root().dataset.theme).toBe('light'));
    expect([...harness.hub.users.values()][0]!.settings.theme).toBe('system');
    // the language page's save keeps the theme: its body names none
    fireEvent.click(screen.getByTestId('settings.appearance.theme.dark'));
    await waitFor(() => expect(root().dataset.theme).toBe('dark'));
    fireEvent.change(screen.getByTestId('settings.language.select'), { target: { value: 'de' } });
    expect(await screen.findByTestId('settings.language.saved')).toBeVisible();
    expect([...harness.hub.users.values()][0]!.settings).toMatchObject({ locale: 'de', theme: 'dark' });
    expect(screen.getByRole('heading', { level: 2, name: 'Oberfläche' })).toBeVisible();
    expect(screen.getByTestId('settings.appearance.theme.system')).toHaveTextContent('System');
  });

  it('keeps the stored choice when the hub refuses, and says so', async () => {
    const harness = await preferences(ON, 'light');
    harness.hub.override.set('PUT /v1/me/settings', new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('settings.appearance.theme.dark'));
    expect(await screen.findByTestId('settings.appearance.error')).toHaveTextContent('Service unavailable');
    expect(screen.getByTestId('settings.appearance.theme.light')).toHaveAttribute('aria-pressed', 'true');
    expect(root().dataset.theme).toBe('light');
    expect(screen.queryByTestId('settings.appearance.saved')).toBeNull();
  });

  it('shows nothing as chosen that the hub has not answered, and sends one request at a time', async () => {
    const harness = await preferences(ON);
    let answer: (value: unknown) => void = () => undefined;
    const sent: unknown[] = [];
    harness.hub.override.set('PUT /v1/me/settings', (body) => {
      sent.push(body);
      return new Promise((resolve) => {
        answer = resolve;
      });
    });
    fireEvent.click(screen.getByTestId('settings.appearance.theme.dark'));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(screen.getByTestId('settings.appearance.theme')).toHaveAttribute('data-saving', 'true');
    // the hub has not answered: the page still shows the stored value, and a second click sends nothing
    expect(screen.getByTestId('settings.appearance.theme.system')).toHaveAttribute('aria-pressed', 'true');
    expect(root().dataset.theme).toBe('light');
    fireEvent.click(screen.getByTestId('settings.appearance.theme.light'));
    expect(sent).toHaveLength(1);
    await act(async () => answer({ model_access: 'auto', model_id: null, locale: 'en', theme: 'dark' }));
    expect(await screen.findByTestId('settings.appearance.saved')).toBeVisible();
    expect(screen.getByTestId('settings.appearance.theme')).toHaveAttribute('data-saving', 'false');
    expect(root().dataset.theme).toBe('dark');
    // the click made while the first save was on its way was dropped, not queued behind it
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(sent).toHaveLength(1);
    expect(screen.getByTestId('settings.appearance.theme.dark')).toHaveAttribute('aria-pressed', 'true');
  });
});

describe('the app on a hub with work management switched off', () => {
  // owner decisions of 2026-12-18 (theme choices A and B): this fails if the theme is tied to the switch again
  it.each([
    ['switched off', OFF],
    ['from before the switch', CONFIG],
  ])('shows the section, saves the choice and applies it on a hub %s', async (_name, config) => {
    device.dark = false;
    const harness = await preferences(config);
    expect(root().dataset.theme).toBe('light');
    const appearance = screen.getByTestId('settings.appearance');
    expect(appearance).toBeVisible();
    expect(screen.getByTestId('settings.language')).toBeVisible();
    fireEvent.click(screen.getByTestId('settings.appearance.theme.dark'));
    expect(await screen.findByTestId('settings.appearance.saved')).toHaveTextContent('Saved');
    // the request carried the theme, the hub stored it, and the page is dark although the device asks for light
    const put = harness.hub.log.filter((entry) => entry.target === '/v1/me/settings');
    expect(put).toHaveLength(1);
    expect([...harness.hub.users.values()][0]!.settings.theme).toBe('dark');
    expect(screen.getByTestId('settings.appearance.theme.dark')).toHaveAttribute('aria-pressed', 'true');
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
  });

  it.each([
    ['switched off', OFF],
    ['from before the switch', CONFIG],
  ])('applies a stored choice whatever the device asks for on a hub %s', async (_name, config) => {
    device.dark = false;
    await preferences(config, 'dark');
    expect(root().dataset.theme).toBe('dark');
    expect(screen.getByTestId('settings.appearance.theme.dark')).toHaveAttribute('aria-pressed', 'true');
    act(() => device.turn(true));
    expect(root().dataset.theme).toBe('dark');
  });

  it('lists the sections of a page for the features of the hub', () => {
    const Component = () => null;
    const plain = { id: 'plain', order: 1, titleKey: 'plain.title', page: 'preferences' as const, Component };
    const gated = { ...plain, id: 'gated', feature: 'work_management' };
    const other = { ...plain, id: 'other', page: 'account' as const };
    const all = [plain, gated, other];
    expect(shownSections(all, 'preferences', () => true).map((found) => found.id)).toEqual(['plain', 'gated']);
    expect(shownSections(all, 'preferences', () => false).map((found) => found.id)).toEqual(['plain']);
    expect(shownSections(all, 'account', () => false).map((found) => found.id)).toEqual(['other']);
    // a section's feature is a name of the hub's switches or absent
    expect(() => settingsSections({ './x/index.tsx': { section: { ...plain, feature: true } } })).toThrow('section');
    expect(settingsSections({ './x/index.tsx': { section: gated } })).toEqual([gated]);
  });
});

describe('a page that keeps its own look', () => {
  it('has no look applied to the document while it is shown, however many such pages there are', () => {
    const store = createStore();
    device.dark = true;
    const applied = renderHook(() => useAppliedTheme(ON, store));
    expect(root().dataset.theme).toBe('dark');
    expect(ownLookShown()).toBe(false);
    const page = render(<OwnLook />);
    // the document is the one of before the theme: no attribute, the browser theme colour of the base
    expect(ownLookShown()).toBe(true);
    expect(root().hasAttribute('data-theme')).toBe(false);
    expect(meta.content).toBe('#ffffff');
    // a stored choice changes nothing while the page is shown
    act(() => setTheme(store, 'dark'));
    expect(root().hasAttribute('data-theme')).toBe(false);
    const second = render(<OwnLook />);
    page.unmount();
    expect(ownLookShown()).toBe(true);
    expect(root().hasAttribute('data-theme')).toBe(false);
    second.unmount();
    expect(ownLookShown()).toBe(false);
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
    applied.unmount();
  });

  it('is the landing page: no look on `/`, also on the way there and back inside the app', async () => {
    device.dark = true;
    const harness = await renderApp('/', { config: ON });
    await screen.findByTestId('landing.page');
    expect(root().hasAttribute('data-theme')).toBe(false);
    expect(meta.content).toBe('#ffffff');
    // client-side to the sign-in page, which follows the device, and back
    await act(async () => harness.router.navigate('/login'));
    await screen.findByTestId('login.page');
    expect(root().dataset.theme).toBe('dark');
    expect(meta.content).toBe('#1a1b1e');
    await act(async () => harness.router.navigate('/'));
    await screen.findByTestId('landing.page');
    expect(root().hasAttribute('data-theme')).toBe(false);
    expect(meta.content).toBe('#ffffff');
    harness.view.unmount();
    expect(ownLookShown()).toBe(false);
  });
});

describe('the parts that keep their look', () => {
  it('draws the mark of a closed task and the start loader with tokens of the theme', async () => {
    const { BootLoader } = await import('../../src/ui/app/BootLoader');
    const { I18nProvider } = await import('../../src/ui/i18n');
    const { createI18n } = await import('../../src/core/i18n');
    const view = render(
      <I18nProvider value={createI18n('en')}>
        <BootLoader />
      </I18nProvider>,
    );
    expect(view.getByTestId('boot.loader').querySelector('path')).toHaveClass('stroke-theme-loader');
    expect(view.getByTestId('boot.loader').querySelector('path')).not.toHaveAttribute('stroke');
  });
});
