// Push in the UI: the settings section "Push notifications" (this device on and off, the permission asked only on the
// click, the browser's limits and the iPhone hint, every push device of the account with "this device" and "Remove",
// the failures, German and English), its lazy entry, the start of push on a signed-in page with the push worker (and
// nothing without it), and switching push off before a sign-out.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { type ReactNode, StrictMode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n, type Locale } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { PushEnv } from '../../src/core/push/device';
import { I18nProvider } from '../../src/ui/i18n';
import { appBadge, pushRegistration, pushSignOut, signOutHere, usePushStart } from '../../src/ui/push/start';
import { LazyPushSection, section } from '../../src/ui/settings/sections/push';
import { PushDevicesScreen } from '../../src/ui/settings/sections/push/PushDevicesScreen';
import { PushView } from '../../src/ui/settings/sections/push/PushView';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { type FakeHub, sha256, world } from '../core/push/fakes';
import { appStandIn } from './app-stand-in';

const mocks = vi.hoisted(() => ({ startPage: vi.fn((..._args: unknown[]) => vi.fn()) }));
// the push start module is a lazy chunk; it loads a little later, like a chunk over the network
vi.mock('../../src/core/push/open', async () => {
  await new Promise((resolve) => setTimeout(resolve, 30));
  return { startPage: mocks.startPage };
});

const IPHONE_SAFARI =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1';

afterEach(() => {
  Reflect.deleteProperty(navigator, 'serviceWorker');
  mocks.startPage.mockClear();
});

function mount(
  env: PushEnv | undefined,
  client: FakeHub,
  locale: Locale = 'en',
  view: ReactNode = <PushView env={env} />,
) {
  const app = appStandIn({ client });
  return render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://agent.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <MemoryRouter>{view}</MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const ROW = {
  service: 'apple',
  created_at: '2026-11-20T08:00:00.000Z',
  last_used_at: '2026-11-21T09:30:00.000Z',
  lang: 'en',
  keys: {},
};

/** "Remove" of a device's row: the row's menu opened first (the card table's row menu). */
function removeIn(item: HTMLElement): HTMLElement {
  fireEvent.click(within(item).getByTestId('push.devices.menu.more'));
  return within(item).getByTestId('push.devices.remove');
}

describe('settings section "Push notifications"', () => {
  it('is registered and loads its view on demand', async () => {
    expect(section).toMatchObject({ id: 'push', titleKey: 'push.title' });
    expect(createI18n('de').t('push.title')).toBe('Push-Benachrichtigungen');
    const t = world();
    render(
      <AppEnvProvider value={{ app: appStandIn({ client: t.hub }), credentials: {} as never, origin: '' }}>
        <I18nProvider value={createI18n('en')}>
          <LazyPushSection />
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(screen.getByTestId('push.loading')).toHaveTextContent('Loading');
    // jsdom has no service workers: the page's own browser cannot do push
    expect(await screen.findByTestId('push.unsupported')).toHaveTextContent('does not support push notifications');
    expect(screen.queryByTestId('push.device')).toBeNull();
    expect(await screen.findByTestId('push.devices.empty')).toBeInTheDocument();
  });

  it('switches this device on after the permission and lists it as this device', async () => {
    const t = world({}, 'default');
    mount(t.env, t.hub);
    const toggle = screen.getByTestId('push.device');
    // no sentence explains the section (the DFX Work design)
    expect(screen.queryByText(/also while the page is closed/)).toBeNull();
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toHaveAttribute('role', 'switch');
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(toggle).toHaveAccessibleName('On this device');
    expect(await screen.findByTestId('push.devices.empty')).toHaveTextContent('No device receives push notifications.');
    expect(t.notification.requestPermission).not.toHaveBeenCalled();

    fireEvent.click(toggle);
    expect(screen.getByTestId('push.saving')).toHaveTextContent('Saving');
    expect(await screen.findByTestId('push.notice')).toHaveTextContent('Push notifications are on for this device.');
    expect(screen.getByTestId('push.notice')).toHaveAttribute('role', 'status');
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    expect(toggle).toHaveTextContent('On');
    expect(t.hub.rows).toMatchObject([{ lang: 'en' }]);
    const item = await screen.findByTestId('push.devices.item');
    expect(within(item).getByTestId('push.devices.own')).toHaveTextContent('this device');
    expect(item).toHaveTextContent('Chrome or Android (Google)');
    expect(item).toHaveTextContent('No notification yet');
    // the row's menu names the device it removes
    expect(within(item).getByTestId('push.devices.menu.more')).toHaveAccessibleName(
      /^Actions for Chrome or Android \(Google\), added /,
    );

    fireEvent.click(toggle);
    expect(await screen.findByText('Push notifications are off for this device.')).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(await screen.findByTestId('push.devices.empty')).toBeInTheDocument();
    expect(t.hub.rows).toEqual([]);
  });

  it('posts the German language and shows German texts', async () => {
    const t = world({}, 'default');
    mount(t.env, t.hub, 'de');
    const toggle = screen.getByTestId('push.device');
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toHaveTextContent('Aus');
    fireEvent.click(toggle);
    expect(await screen.findByTestId('push.notice')).toHaveTextContent('für dieses Gerät eingeschaltet');
    expect(t.hub.rows).toMatchObject([{ lang: 'de' }]);
    expect(await screen.findByTestId('push.devices.own')).toHaveTextContent('dieses Gerät');
  });

  it('reports a permission that was not given', async () => {
    const t = world({}, 'default');
    t.notification.requestPermission.mockResolvedValueOnce('denied');
    mount(t.env, t.hub);
    const toggle = screen.getByTestId('push.device');
    await waitFor(() => expect(toggle).toBeEnabled());
    fireEvent.click(toggle);
    const notice = await screen.findByTestId('push.notice');
    expect(notice).toHaveTextContent('Notifications were not allowed.');
    expect(notice).toHaveAttribute('role', 'alert');
    expect(toggle).toHaveAttribute('aria-checked', 'false');
  });

  it('reports a refused switch on and off with the reason', async () => {
    const t = world();
    t.hub.failures.set('POST /v1/me/push-subscriptions', new HubError('request_invalid', 400));
    mount(t.env, t.hub);
    const toggle = screen.getByTestId('push.device');
    await waitFor(() => expect(toggle).toBeEnabled());
    fireEvent.click(toggle);
    expect(await screen.findByTestId('push.notice')).toHaveTextContent(
      /^Push notifications could not be switched on: /,
    );
    expect(toggle).toHaveAttribute('aria-checked', 'false');

    await waitFor(() => expect(toggle).toBeEnabled());
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'));
    await waitFor(() => expect(toggle).toBeEnabled());
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    fireEvent.click(toggle);
    expect(await screen.findByTestId('push.notice')).toHaveTextContent(
      /^Push notifications could not be switched off: /,
    );
    // the browser unsubscribed even though the hub refused
    expect(toggle).toHaveAttribute('aria-checked', 'false');
  });

  it('shows the limits of the browser and the iPhone hint', async () => {
    const none = world({ container: undefined, userAgent: IPHONE_SAFARI });
    const { unmount } = mount(none.env, none.hub);
    expect(screen.getByTestId('push.unsupported')).toBeInTheDocument();
    expect(screen.getByTestId('push.ios-hint')).toHaveTextContent('Share > Add to Home Screen');
    expect(screen.queryByTestId('push.device')).toBeNull();
    await screen.findByTestId('push.devices.empty');
    unmount();

    const blocked = world({}, 'denied');
    mount(blocked.env, blocked.hub, 'de');
    expect(screen.getByTestId('push.denied')).toHaveTextContent('blockiert');
    expect(screen.queryByTestId('push.ios-hint')).toBeNull();
    await screen.findByTestId('push.devices.empty');
    expect(screen.getByTestId('push.device')).toBeDisabled();
  });

  it('still switches off a subscription whose notifications were blocked later', async () => {
    const t = world({}, 'denied');
    t.container.registered = true;
    t.manager.existing(t.hub.key);
    mount(t.env, t.hub);
    const toggle = screen.getByTestId('push.device');
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'false'));
  });

  it('lists every device of the account and removes one', async () => {
    const t = world();
    t.hub.rows.push(
      { ...ROW, subscription_id: 'a', endpoint: 'https://web.push.apple.com/a' },
      { ...ROW, subscription_id: 'm', service: 'mozilla', endpoint: 'https://updates.push.services.mozilla.com/m' },
      { ...ROW, subscription_id: 'w', service: 'microsoft', endpoint: 'https://wns.example/w', last_used_at: null },
      { ...ROW, subscription_id: 'x', service: 'pigeon', endpoint: 'https://pigeon.example/x' },
    );
    mount(t.env, t.hub);
    const items = await screen.findAllByTestId('push.devices.item');
    expect(items.map((item) => item.getAttribute('data-id')).sort()).toEqual(['a', 'm', 'w', 'x']);
    const text = screen.getByTestId('push.devices').textContent!;
    for (const name of ['Safari (Apple)', 'Firefox (Mozilla)', 'Edge (Microsoft)', 'Other browser (pigeon)']) {
      expect(text).toContain(name);
    }
    expect(text).toContain('Last notification');
    expect(screen.queryByTestId('push.devices.own')).toBeNull();

    const apple = items.find((item) => item.getAttribute('data-id') === 'a')!;
    fireEvent.click(removeIn(apple));
    expect(await screen.findByTestId('push.notice')).toHaveTextContent('The device was removed.');
    await waitFor(() => expect(screen.getAllByTestId('push.devices.item')).toHaveLength(3));
    expect(t.hub.rows.map((row) => row.subscription_id)).not.toContain('a');

    t.hub.failures.set('DELETE /v1/me/push-subscriptions/m', new HubError('forbidden', 403));
    const mozilla = screen.getAllByTestId('push.devices.item').find((item) => item.getAttribute('data-id') === 'm')!;
    fireEvent.click(removeIn(mozilla));
    expect(await screen.findByTestId('push.notice')).toHaveTextContent(/^The device could not be removed: /);
    expect(screen.getByTestId('push.notice')).toHaveAttribute('role', 'alert');
  });

  it('shows the newest ten of more and leads to the page of all of them, which removes one too', async () => {
    const t = world();
    for (let n = 0; n < 11; n += 1)
      t.hub.rows.push({ ...ROW, subscription_id: `s${n}`, endpoint: `https://web.push.apple.com/${n}` });
    // this browser was added last: it stands first, and the hub names it as the own one
    t.container.registered = true;
    const mine = t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    t.hub.rows.push({ ...ROW, subscription_id: 'mine', endpoint: mine.endpoint });
    const newest = t.hub.rows.map((row) => row.subscription_id).reverse();
    const section = mount(t.env, t.hub);
    const shown = await screen.findAllByTestId('push.devices.item');
    expect(shown.map((item) => item.getAttribute('data-id'))).toEqual(newest.slice(0, 10));
    expect(within(shown[0]!).getByTestId('push.devices.own')).toBeInTheDocument();
    const all = screen.getByTestId('push.newest.show-all');
    expect(all).toHaveAttribute('href', '/settings/preferences/push');
    expect(all).toHaveTextContent('12');
    section.unmount();
    mount(t.env, t.hub, 'en', <PushDevicesScreen env={t.env} />);
    const items = await screen.findAllByTestId('push.devices.item');
    expect(items.map((item) => item.getAttribute('data-id'))).toEqual(newest);
    expect(screen.getAllByTestId('push.devices.own')).toHaveLength(1);
    expect(screen.getByTestId('push.all.back')).toHaveAttribute('href', '/settings/preferences');
    fireEvent.click(removeIn(items[11]!));
    expect(await screen.findByTestId('push.notice')).toHaveTextContent('The device was removed.');
    await waitFor(() => expect(screen.getAllByTestId('push.devices.item')).toHaveLength(11));
  });

  it('orders and searches every device on its page', async () => {
    const t = world();
    t.container.registered = true;
    const mine = t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    const at = (day: number) => `2026-11-2${day}T09:30:00.000Z`;
    t.hub.rows.push(
      { ...ROW, subscription_id: 'm', service: 'mozilla', endpoint: 'https://push.example/m', last_used_at: at(2) },
      { ...ROW, subscription_id: 'mine', service: 'google', endpoint: mine.endpoint, last_used_at: null },
      { ...ROW, subscription_id: 'w', service: 'microsoft', endpoint: 'https://push.example/w', last_used_at: at(4) },
    );
    mount(t.env, t.hub, 'en', <PushDevicesScreen env={t.env} />);
    await screen.findAllByTestId('push.devices.item');
    const shown = () => screen.getAllByTestId('push.devices.item').map((item) => item.getAttribute('data-id'));
    expect(shown()).toEqual(['w', 'mine', 'm']);
    const sort = screen.getByTestId('push.all.sort');
    for (const [value, order] of [
      ['oldest', ['m', 'mine', 'w']],
      ['last', ['w', 'm', 'mine']],
      // Chrome, Edge, Firefox
      ['name', ['mine', 'w', 'm']],
    ] as const) {
      fireEvent.change(sort, { target: { value } });
      await waitFor(() => expect(shown(), value).toEqual(order));
    }
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'this device' } });
    await waitFor(() => expect(shown()).toEqual(['mine']));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'firefox' } });
    await waitFor(() => expect(shown()).toEqual(['m']));
  });

  it('removing this device switches it off here', async () => {
    const t = world();
    t.container.registered = true;
    const mine = t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    t.hub.rows.push({ ...ROW, service: 'google', subscription_id: 'me', endpoint: mine.endpoint });
    mount(t.env, t.hub);
    const own = await screen.findByTestId('push.devices.own');
    expect(screen.getByTestId('push.device')).toHaveAttribute('aria-checked', 'true');
    expect(sha256(mine.endpoint)).toHaveLength(64);
    fireEvent.click(removeIn(own.closest('[data-testid="push.devices.item"]')! as HTMLElement));
    expect(await screen.findByTestId('push.notice')).toHaveTextContent('The device was removed.');
    expect(screen.getByTestId('push.device')).toHaveAttribute('aria-checked', 'false');
    expect(mine.unsubscribe).toHaveBeenCalled();
    expect(t.hub.rows).toEqual([]);
  });

  it('shows this device off after its removal failed at the hub', async () => {
    const t = world();
    t.container.registered = true;
    const mine = t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    t.hub.rows.push({ ...ROW, service: 'google', subscription_id: 'me', endpoint: mine.endpoint });
    t.hub.failures.set('DELETE /v1/me/push-subscriptions/me', new HubError('unavailable', 503));
    mount(t.env, t.hub);
    const own = await screen.findByTestId('push.devices.own');
    expect(screen.getByTestId('push.device')).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(removeIn(own.closest('[data-testid="push.devices.item"]')! as HTMLElement));
    expect(await screen.findByTestId('push.notice')).toHaveTextContent(/^The device could not be removed: /);
    // this browser unsubscribed even though the hub refused
    await waitFor(() => expect(screen.getByTestId('push.device')).toHaveAttribute('aria-checked', 'false'));
    expect(mine.unsubscribe).toHaveBeenCalled();
  });

  it('reports a list that cannot be loaded and loads it again', async () => {
    const t = world();
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    mount(t.env, t.hub);
    const failed = await screen.findByTestId('push.devices.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent(/^The devices could not be loaded: /);
    fireEvent.click(screen.getByTestId('push.devices.retry'));
    expect(screen.getByTestId('push.devices.loading')).toBeInTheDocument();
    expect(await screen.findByTestId('push.devices.empty')).toBeInTheDocument();
  });

  it('says on the page of all devices that they do not load, and loads them again', async () => {
    const t = world();
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    mount(t.env, t.hub, 'en', <PushDevicesScreen env={t.env} />);
    expect(await screen.findByTestId('push.devices.failed')).toHaveAttribute('data-code', 'unavailable');
    // a list that was not read is not called empty
    expect(screen.queryByTestId('push.devices.empty')).toBeNull();
    fireEvent.click(screen.getByTestId('push.devices.retry'));
    expect(await screen.findByTestId('push.devices.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('push.devices.failed')).toBeNull();
  });

  it('drops answers that arrive after the section was closed', async () => {
    const t = world();
    let release = t.hub.hold('GET /v1/me/push-subscriptions');
    const first = mount(t.env, t.hub);
    await waitFor(() => expect(t.hub.calls).toContain('GET /v1/me/push-subscriptions'));
    first.unmount();
    release();

    release = t.hub.hold('GET /v1/me/push-subscriptions');
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    const second = mount(t.env, t.hub);
    await waitFor(() => expect(t.hub.calls.filter((call) => call === 'GET /v1/me/push-subscriptions')).toHaveLength(2));
    second.unmount();
    release();
    await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
  });
});

function Starter({ client, lang = 'en' }: { readonly client: FakeHub | null; readonly lang?: Locale }) {
  usePushStart(client, lang, navigateSpy);
  return null;
}
const navigateSpy = vi.fn();

const setWorker = (getRegistration: () => Promise<unknown>) =>
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: { getRegistration } });

describe('start of push on a signed-in page', () => {
  it('loads nothing without service workers, a worker or a session', async () => {
    const t = world();
    render(<Starter client={t.hub} />);
    expect(await pushRegistration()).toBeUndefined();
    const getRegistration = vi.fn(async () => undefined);
    setWorker(getRegistration);
    render(<Starter client={null} />);
    expect(getRegistration).not.toHaveBeenCalled();
    render(<Starter client={t.hub} />);
    await waitFor(() => expect(getRegistration).toHaveBeenCalledWith('/'));
    setWorker(() => Promise.reject(new Error('blocked')));
    expect(await pushRegistration()).toBeUndefined();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(mocks.startPage).not.toHaveBeenCalled();
  });

  // the first test that loads the push chunk: it arrives only after the page left
  it('does not start once the page left, and survives a start that fails', async () => {
    const t = world();
    let found!: (value: unknown) => void;
    setWorker(() => new Promise((resolve) => (found = resolve)));
    const early = render(<Starter client={t.hub} />);
    early.unmount();
    found({ scope: '/' });

    setWorker(async () => ({ scope: '/' }));
    const late = render(<Starter client={t.hub} />);
    await new Promise((resolve) => setTimeout(resolve, 0));
    late.unmount();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(mocks.startPage).not.toHaveBeenCalled();

    mocks.startPage.mockImplementationOnce(() => {
      throw new Error('broken');
    });
    const failing = render(<Starter client={t.hub} />);
    await waitFor(() => expect(mocks.startPage).toHaveBeenCalledOnce());
    failing.unmount();
  });

  it('starts push with the client, the registration, the language and the router, and stops it again', async () => {
    const t = world();
    const registration = { scope: '/' };
    setWorker(async () => registration);
    const stop = vi.fn();
    mocks.startPage.mockReturnValueOnce(stop);
    const view = render(
      <StrictMode>
        <Starter client={t.hub} lang="de" />
      </StrictMode>,
    );
    await waitFor(() => expect(mocks.startPage).toHaveBeenCalledWith(t.hub, registration, 'de', navigateSpy));
    expect(mocks.startPage).toHaveBeenCalledOnce();
    view.unmount();
    expect(stop).toHaveBeenCalledOnce();
  });
});

describe('app badge', () => {
  afterEach(() => {
    Reflect.deleteProperty(navigator, 'setAppBadge');
    Reflect.deleteProperty(navigator, 'clearAppBadge');
  });

  it('sets the count, clears it at none and ignores a refusal', async () => {
    const setAppBadge = vi.fn(async (_count: number) => undefined);
    const clearAppBadge = vi.fn(async () => Promise.reject(new Error('not installed')));
    Object.assign(navigator, { setAppBadge, clearAppBadge });
    appBadge(4);
    expect(setAppBadge).toHaveBeenCalledWith(4);
    appBadge(0);
    expect(clearAppBadge).toHaveBeenCalledOnce();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

  it('does nothing where the browser has no badge', () => {
    expect(() => {
      appBadge(2);
      appBadge(0);
    }).not.toThrow();
  });
});

describe('push at sign-out', () => {
  const pageWith = (t: ReturnType<typeof world>) => {
    setWorker(() => t.container.getRegistration());
    Object.assign(window, { PushManager: class {}, Notification: t.notification });
  };

  afterEach(() => {
    Reflect.deleteProperty(window, 'PushManager');
    Reflect.deleteProperty(window, 'Notification');
  });

  it('switches push off for this browser and deletes its row at the hub', async () => {
    const t = world();
    pageWith(t);
    t.container.registered = true;
    const mine = t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    t.hub.rows.push({ ...ROW, subscription_id: 'me', endpoint: mine.endpoint });
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: t.container });
    await pushSignOut(t.hub);
    expect(t.hub.rows).toEqual([]);
    expect(mine.unsubscribe).toHaveBeenCalled();
    expect(window.localStorage.getItem('agent-push-off')).toBe('1');
    window.localStorage.clear();
  });

  it('clears the app badge at sign-out, also without the worker', async () => {
    const clearAppBadge = vi.fn(async () => undefined);
    Object.assign(navigator, { clearAppBadge });
    try {
      await pushSignOut(world().hub);
      expect(clearAppBadge).toHaveBeenCalledOnce();
    } finally {
      Reflect.deleteProperty(navigator, 'clearAppBadge');
    }
  });

  it('signs out only after push was switched off', async () => {
    const t = world();
    pageWith(t);
    t.container.registered = true;
    const mine = t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    t.hub.rows.push({ ...ROW, subscription_id: 'me', endpoint: mine.endpoint });
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: t.container });
    const signOut = vi.fn(async () => {
      expect(t.hub.rows).toEqual([]);
      expect(mine.unsubscribe).toHaveBeenCalled();
    });
    await signOutHere({ client: t.hub, signOut });
    expect(signOut).toHaveBeenCalledOnce();
    window.localStorage.clear();
  });

  it('does nothing without the worker, waits at most a moment and ignores a refusal', async () => {
    const t = world();
    await pushSignOut(t.hub);
    pageWith(t);
    await pushSignOut(t.hub);
    expect(t.hub.calls).toEqual([]);

    t.container.registered = true;
    t.manager.existing(t.hub.key);
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: t.container });
    const release = t.hub.hold('GET /v1/me/push-subscriptions');
    await pushSignOut(t.hub, 10);
    release();

    t.manager.existing(t.hub.key);
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    await expect(pushSignOut(t.hub)).resolves.toBeUndefined();
    window.localStorage.clear();
  });
});
