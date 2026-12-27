// The unique name of an organization in the address of the real app (ADR-2813, 06-web.md section 2.4): shell, screens and
// `AppSession` in jsdom with the app's own router over the browser's history. The address and every link carry the
// name, the app and its requests the ID; an org the user does not belong to is "not found", named by ID or by name.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { prepareOrg, preparePrivateOrg } from '../../src/core/account/genesis';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { orgNames } from '../../src/core/org/unique-name';
import { OPEN_MESSAGE } from '../../src/core/push/open';
import { SESSION_VM_CPUS_DEFAULT } from '../../src/core/vmsize';
import { appRoutes, createAppRouter } from '../../src/ui/router';
import { App } from '../../src/ui/shell/App';
import { HubFailure, ORIGIN } from '../core/account/hub';
import { world } from '../core/push/fakes';
import { makeApp } from './harness';

type Made = Awaited<ReturnType<typeof makeApp>>;
type Names = { unique_name: string | null; former_names: string[] };

const FOREIGN = '0190f000-0000-7000-8000-0000000000f1';
const TASK = '0190f000-0000-7000-8000-00000000000a';

const routers: { dispose: () => void }[] = [];
function closeAll() {
  cleanup();
  for (const router of routers.splice(0)) router.dispose();
  window.history.replaceState(null, '', '/');
}
afterEach(closeAll);

const address = () => window.location.pathname + window.location.search + window.location.hash;

/** A registered user with an org called `names` at the hub; signed in, or signed out again. */
async function signedIn(names: Names | null, options: { out?: boolean } = {}): Promise<{ made: Made; org: string }> {
  const made = await makeApp();
  made.auth.prf = true;
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  const login = await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN });
  await made.app.begin(login);
  await made.app.unlock(registration.identity);
  await made.app.uploadPasskeySlot(login, registration.identity);
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await made.hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  if (names !== null) made.hub.orgNames.set(prepared.org, names);
  await made.app.installOrg(prepared);
  if (options.out === true) await made.app.signOut();
  made.hub.log.length = 0;
  return { made, org: prepared.org };
}

/** A second organization of the signed-in user, called `names` at the hub. */
async function another(made: Made, names: Names): Promise<string> {
  const prepared = await prepareOrg({
    userId: made.app.userId!,
    identity: made.app.store.getState().me.identity!,
    displayName: 'Ada',
    orgName: 'Labs',
    locale: 'en',
    sessionVmCpus: SESSION_VM_CPUS_DEFAULT,
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  made.hub.orgNames.set(prepared.org, names);
  await made.app.installOrg(prepared);
  made.hub.log.length = 0;
  return prepared.org;
}

/** Holds every answer of `GET /v1/me` until the returned function is called. */
function holdProfile(made: Made): () => void {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  const user = made.hub.users.get(made.app.userId!)!;
  made.hub.override.set('GET /v1/me', async () => {
    await held;
    return made.hub.me(user);
  });
  return release;
}

/** Opens `path` in the browser with the router the app makes for itself. */
function open(made: Made, path: string) {
  window.history.replaceState(null, '', path);
  const router = createAppRouter(appRoutes(), () => made.app.store.getState().me.profile);
  routers.push(router);
  render(<App env={{ app: made.app, credentials: made.auth, origin: ORIGIN }} languages={['en']} router={router} />);
  return router;
}

const targets = (made: Made) => made.hub.log.map((entry) => entry.target);
const profileReads = (made: Made) => targets(made).filter((target) => target === '/v1/me').length;

describe('an organization with a unique name', () => {
  it('shows the name in the address and in every link, for a link with the ID, the name and a former name', async () => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: ['dfx-old'] });
    for (const segment of [org, 'dfx', 'dfx-old']) {
      const length = window.history.length;
      const router = open(made, `/o/${segment}/workgroups?a=1#b`);
      await screen.findByTestId('workgroups.screen');
      expect(address()).toBe('/o/dfx/workgroups?a=1#b');
      expect(window.history.length).toBe(length);
      expect(router.state.location.pathname).toBe(`/o/${org}/workgroups`);
      expect(made.app.store.getState().session.activeOrg).toBe(org);
      // a copied link, one opened in a new tab and a middle click take the `href`
      const item = screen.getAllByTestId('workgroups.item.name')[0]!;
      expect(item.getAttribute('href')).toMatch(/^\/o\/dfx\/w\/[0-9a-f-]{36}$/);
      expect(document.querySelectorAll(`a[href*="/o/${org}"]`)).toHaveLength(0);
      closeAll();
    }
    // the names come with the profile alone: no request for them, and none with a name in place of the ID
    expect(profileReads(made)).toBe(0);
    expect(targets(made).filter((target) => target.includes('dfx'))).toEqual([]);
  });

  it('follows a link inside the app with the name shown, and back again', async () => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const router = open(made, '/o/dfx/workgroups');
    fireEvent.click((await screen.findAllByTestId('workgroups.item.name'))[0]!);
    await waitFor(() => expect(address()).toMatch(/^\/o\/dfx\/w\//));
    expect(router.state.location.pathname.startsWith(`/o/${org}/w/`)).toBe(true);
    act(() => window.history.back());
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${org}/workgroups`));
    expect(address()).toBe('/o/dfx/workgroups');
  });

  it('follows a name that is set, changed and removed in place, without a navigation', async () => {
    const { made, org } = await signedIn(null);
    const router = open(made, `/o/${org}/workgroups?a=1#b`);
    const link = (await screen.findAllByTestId('workgroups.item.name'))[0]!;
    const rest = link.getAttribute('href')!.slice(`/o/${org}`.length);
    expect(address()).toBe(`/o/${org}/workgroups?a=1#b`);
    const { location } = router.state;
    const state: unknown = window.history.state;
    const length = window.history.length;
    const steps: readonly [Names, string][] = [
      [{ unique_name: 'dfx', former_names: [] }, 'dfx'],
      [{ unique_name: 'dfx-labs', former_names: ['dfx'] }, 'dfx-labs'],
      [{ unique_name: null, former_names: ['dfx-labs', 'dfx'] }, org],
    ];
    for (const [names, segment] of steps) {
      made.hub.orgNames.set(org, names);
      await act(async () => {
        await made.app.loadMe();
      });
      expect(address()).toBe(`/o/${segment}/workgroups?a=1#b`);
      // the link of the page is the same element with a new address: nothing was mounted anew
      expect(link).toBeInTheDocument();
      expect(link).toHaveAttribute('href', `/o/${segment}${rest}`);
    }
    expect(router.state.location).toBe(location);
    expect(window.history.state).toEqual(state);
    expect(window.history.length).toBe(length);
  });

  it.each(['name', 'ID'])('opens a deep link with the %s after the sign-in', async (kind) => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] }, { out: true });
    const link = `/o/${kind === 'ID' ? org : 'dfx'}/t/${TASK}?tab=chat`;
    const router = open(made, link);
    fireEvent.click(await screen.findByTestId('login.submit'));
    // before the sign-in nobody knows the names: the link waits as it was opened
    expect(new URLSearchParams(window.location.search).get('next')).toBe(link);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${org}/t/${TASK}`));
    expect(address()).toBe(`/o/dfx/t/${TASK}?tab=chat`);
    await screen.findByTestId('task.error', {}, { timeout: 5000 });
    expect(targets(made).filter((target) => target.includes('dfx'))).toEqual([]);
  });

  it('resolves a name that reaches the router untranslated before any page of it is shown', async () => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const router = open(made, '/settings');
    await screen.findByTestId('settings.page');
    await act(async () => router.navigate('/o/dfx/workgroups?a=1#b', { state: { from: 'push' } }));
    await screen.findByTestId('workgroups.screen');
    expect(router.state.location).toMatchObject({
      pathname: `/o/${org}/workgroups`,
      search: '?a=1',
      hash: '#b',
      state: { from: 'push' },
    });
    expect(address()).toBe('/o/dfx/workgroups?a=1#b');
  });

  it.each([
    ['current', '%64fx'],
    ['former', 'dfx%2Dold'],
  ])('resolves a percent-encoded %s name that reaches the router untranslated', async (_, segment) => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: ['dfx-old'] });
    const router = open(made, '/settings');
    await screen.findByTestId('settings.page');
    await act(async () => router.navigate(`/o/${segment}/workgroups?a=1#b`));
    await screen.findByTestId('workgroups.screen');
    expect(router.state.location.pathname).toBe(`/o/${org}/workgroups`);
    expect(address()).toBe('/o/dfx/workgroups?a=1#b');
    // known without another read of the profile
    expect(profileReads(made)).toBe(0);
  });

  it.each([
    ['current', '%64fx'],
    ['former', 'dfx%2Dold'],
  ])('opens a percent-encoded %s name once the profile is read', async (_, segment) => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: ['dfx-old'] });
    made.app.store.update('me', (me) => ({ ...me, profile: null }));
    const router = open(made, `/o/${segment}/workgroups`);
    await screen.findByTestId('shell.header');
    expect(screen.queryByTestId('notfound.page')).toBeNull();
    await act(async () => {
      await made.app.loadMe();
    });
    await screen.findByTestId('workgroups.screen');
    expect(router.state.location.pathname).toBe(`/o/${org}/workgroups`);
    expect(address()).toBe('/o/dfx/workgroups');
  });
});

describe('before the profile is known', () => {
  it.each(['name', 'ID'])('is never "not found" for the %s, and opens once the profile is read', async (kind) => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] });
    made.app.store.update('me', (me) => ({ ...me, profile: null }));
    const router = open(made, `/o/${kind === 'ID' ? org : 'dfx'}/workgroups`);
    await screen.findByTestId('shell.header');
    expect(screen.queryByTestId('notfound.page')).toBeNull();
    // the ID is the org at once, as its page loads; a name reaches no page and no request
    expect(made.app.store.getState().session.activeOrg).toBe(kind === 'ID' ? org : null);
    expect(targets(made).filter((target) => target.includes('dfx'))).toEqual([]);
    await act(async () => {
      await made.app.loadMe();
    });
    await screen.findByTestId('workgroups.screen');
    expect(router.state.location.pathname).toBe(`/o/${org}/workgroups`);
    expect(address()).toBe('/o/dfx/workgroups');
  });

  it.each(['name', 'ID'])('waits at the sign-in with the %s when a reload cannot read the profile', async (kind) => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] });
    // the reload: a new app over the session this browser keeps
    const again = await makeApp({ hub: made.hub, auth: made.auth, persist: made.persist });
    await again.app.restore();
    made.hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    const link = `/o/${kind === 'ID' ? org : 'dfx'}/workgroups`;
    open(again, link);
    fireEvent.click(await screen.findByTestId('login.submit'));
    await screen.findByTestId('login.error');
    expect(screen.queryByTestId('notfound.page')).toBeNull();
    expect(new URLSearchParams(window.location.search).get('next')).toBe(link);
    made.hub.override.delete('GET /v1/me');
    fireEvent.click(screen.getByTestId('login.submit'));
    await screen.findByTestId('workgroups.screen', {}, { timeout: 5000 });
    expect(address()).toBe('/o/dfx/workgroups');
  });
});

describe('an organization the user does not belong to', () => {
  it('is the same page for an unknown name, a foreign name and a foreign ID', async () => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const router = open(made, '/o/dfx/workgroups');
    await screen.findByTestId('workgroups.screen');
    const shown: string[] = [];
    for (const segment of ['nobody', FOREIGN]) {
      made.hub.log.length = 0;
      await act(async () => router.navigate(`/o/${segment}/workgroups`));
      const page = await screen.findByTestId('notfound.page');
      expect(within(page).getByTestId('notfound.title')).toHaveTextContent('Page not found');
      expect(screen.queryByTestId('workgroups.loading')).toBeNull();
      expect(document.querySelector(`a[href*="${segment}"]`)).toBeNull();
      shown.push(document.getElementById('content')!.innerHTML);
      // the org shown before stays the active one, and no request names the other
      expect(made.app.store.getState().session.activeOrg).toBe(org);
      expect(targets(made).filter((target) => target.includes(segment))).toEqual([]);
    }
    expect(shown[1]).toBe(shown[0]);
    // the ID reads the user's own profile once too: the org may have been joined in another browser
    await waitFor(() => expect(profileReads(made)).toBe(1));
  });

  it('opens once the profile says it was joined in another browser', async () => {
    const { made, org } = await signedIn(null);
    const orgs = made.hub.users.get(made.app.userId!)!.orgs;
    // this tab read its profile before the org was joined
    const joined = orgs.splice(0);
    await made.app.loadMe();
    orgs.push(...joined);
    open(made, `/o/${org}/workgroups`);
    await screen.findByTestId('workgroups.screen');
    expect(screen.queryByTestId('notfound.page')).toBeNull();
  });

  it('stays "not found" when the profile cannot be read', async () => {
    const { made } = await signedIn(null);
    made.hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    open(made, `/o/${FOREIGN}/workgroups`);
    await screen.findByTestId('notfound.page');
    await waitFor(() => expect(profileReads(made)).toBe(1));
    expect(screen.getByTestId('notfound.page')).toBeInTheDocument();
  });
});

describe('a name the loaded profile does not know', () => {
  afterEach(() => Reflect.deleteProperty(navigator, 'serviceWorker'));

  it('opens the page of a push message with the new name of another organization, without its frame', async () => {
    const { container } = world();
    container.registered = true;
    const listening = vi.spyOn(container, 'addEventListener');
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: container });
    const { made } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const other = await another(made, { unique_name: 'labs', former_names: [] });
    const router = open(made, '/o/dfx/workgroups');
    await screen.findByTestId('workgroups.screen');
    await waitFor(() => expect(listening).toHaveBeenCalledWith('message', expect.any(Function)));
    // the tab's stream is the one of the org it shows: nothing tells it that the other one was renamed
    made.hub.orgNames.set(other, { unique_name: 'labs-new', former_names: ['labs'] });
    const release = holdProfile(made);
    const data = { type: OPEN_MESSAGE, url: '/o/labs-new/workgroups?a=1#b', id: 'click' };
    act(() => void container.dispatchEvent(Object.assign(new Event('message'), { data, ports: [] })));
    // the loading state of the screen area while the profile is read, never "not found"
    await screen.findByTestId('screen.loading');
    expect(screen.queryByTestId('notfound.page')).toBeNull();
    release();
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${other}/workgroups`));
    await screen.findByTestId('workgroups.screen');
    expect(address()).toBe('/o/labs-new/workgroups?a=1#b');
    expect(made.app.store.getState().session.activeOrg).toBe(other);
    expect(profileReads(made)).toBe(1);
    expect(targets(made).filter((target) => target.includes('labs'))).toEqual([]);
  });

  it('is read once per navigation to an unknown name, never for a known name or an ID of the user', async () => {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: ['dfx-old'] });
    const router = open(made, '/o/dfx/workgroups');
    await screen.findByTestId('workgroups.screen');
    for (const segment of ['dfx', 'dfx-old', org]) {
      await act(async () => router.navigate(`/o/${segment}/workgroups?from=${segment}`));
      expect(address()).toBe(`/o/dfx/workgroups?from=${segment}`);
    }
    expect(profileReads(made)).toBe(0);
    await act(async () => router.navigate('/o/nobody/workgroups'));
    await screen.findByTestId('notfound.page');
    expect(profileReads(made)).toBe(1);
    // a profile that is read for another reason asks for nothing more on the same page
    await act(async () => {
      await made.app.loadMe();
    });
    expect(screen.getByTestId('notfound.page')).toBeInTheDocument();
    expect(profileReads(made)).toBe(2);
    // the way back to the address is a navigation of its own
    await act(async () => router.navigate('/o/dfx/workgroups'));
    await screen.findByTestId('workgroups.screen');
    act(() => window.history.back());
    await screen.findByTestId('notfound.page');
    expect(profileReads(made)).toBe(3);
  });

  it('is judged on the profile just read when the app starts with it', async () => {
    const { made } = await signedIn({ unique_name: 'dfx', former_names: [] });
    open(made, '/o/nobody/workgroups');
    await screen.findByTestId('notfound.page');
    expect(profileReads(made)).toBe(0);
  });

  it('is judged on the profile just read after the sign-in', async () => {
    /** Signs in on the way to `segment` and waits for `page`; the reads until the unlock are the sign-in's own. */
    const signInTo = async (segment: string, page: string) => {
      const { made } = await signedIn({ unique_name: 'dfx', former_names: [] }, { out: true });
      const { store } = made.app;
      const loadMe = vi.spyOn(made.app, 'loadMe');
      const own: number[] = [];
      store.subscribe(() => {
        if (own.length === 0 && store.getState().session.phase === 'unlocked') own.push(profileReads(made));
      });
      open(made, `/o/${segment}/workgroups`);
      fireEvent.click(await screen.findByTestId('login.submit'));
      await screen.findByTestId(page, {}, { timeout: 5000 });
      return { own: own[0]!, all: profileReads(made), loads: loadMe.mock.calls.length };
    };
    // the unlock reads the profile, and so does its job `credential-rewrap` (`core/credentials/rotation.ts`)
    const known = await signInTo('dfx', 'workgroups.screen');
    closeAll();
    const unknown = await signInTo('nobody', 'notfound.page');
    expect(known.own).toBeGreaterThan(0);
    // the unknown name adds none to the reads of the same sign-in with a known one
    expect(unknown.all).toBe(known.own);
    expect(unknown.loads).toBe(1);
  });

  it('is "not found" when the profile cannot be read', async () => {
    const { made } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const router = open(made, '/o/dfx/workgroups');
    await screen.findByTestId('workgroups.screen');
    made.hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    await act(async () => router.navigate('/o/nobody/workgroups'));
    await screen.findByTestId('notfound.page');
    expect(profileReads(made)).toBe(1);
  });

  it('leaves a page the user went to meanwhile alone', async () => {
    const { made } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const router = open(made, '/o/dfx/workgroups');
    await screen.findByTestId('workgroups.screen');
    const release = holdProfile(made);
    await act(async () => router.navigate('/o/nobody/workgroups'));
    await screen.findByTestId('screen.loading');
    await act(async () => router.navigate('/o/dfx/workgroups'));
    await screen.findByTestId('workgroups.screen');
    const { profile } = made.app.store.getState().me;
    release();
    await waitFor(() => expect(made.app.store.getState().me.profile).not.toBe(profile));
    await act(async () => undefined);
    expect(screen.getByTestId('workgroups.screen')).toBeInTheDocument();
    expect(address()).toBe('/o/dfx/workgroups');
    expect(profileReads(made)).toBe(1);
  });
});

describe('the dialog of the unique name when the address moves to another organization', () => {
  const puts = (made: Made) => targets(made).filter((target) => target.endsWith('/unique-name'));

  /** The workgroups of `labs`, then those of `dfx` with the dialog of its name open. */
  async function opened() {
    const { made, org } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const other = await another(made, { unique_name: 'labs', former_names: [] });
    const router = open(made, '/o/labs/workgroups');
    await screen.findByTestId('workgroups.screen');
    await act(async () => router.navigate(`/o/${org}/workgroups`));
    expect(address()).toBe('/o/dfx/workgroups');
    fireEvent.click(screen.getByTestId('workgroups.unique-name.open'));
    const back = async () => {
      act(() => window.history.back());
      // the page follows the address: its org is the active one once it is shown
      await waitFor(() => expect(made.app.store.getState().session.activeOrg).toBe(other));
      expect(address()).toBe('/o/labs/workgroups');
    };
    return { made, org, other, back };
  }

  it.each(['name', 'removal'])('ends with the browser Back, with the %s it held', async (kind) => {
    const { made, org, back } = await opened();
    if (kind === 'removal') fireEvent.click(screen.getByTestId('workgroups.unique-name.remove'));
    else fireEvent.change(screen.getByTestId('workgroups.unique-name.name'), { target: { value: 'acme' } });
    await back();
    expect(screen.queryByRole('dialog')).toBeNull();
    // it does not come back with its organization either
    act(() => window.history.forward());
    await waitFor(() => expect(made.app.store.getState().session.activeOrg).toBe(org));
    expect(address()).toBe('/o/dfx/workgroups');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(puts(made)).toEqual([]);
  });

  it('saves a name confirmed before for its own organization, and leaves the dialog opened since alone', async () => {
    const { made, org, other, back } = await opened();
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    made.hub.override.set(`PUT /v1/orgs/${org}/unique-name`, async () => {
      await held;
      made.hub.orgNames.set(org, { unique_name: 'acme', former_names: ['dfx'] });
      return {};
    });
    fireEvent.change(screen.getByTestId('workgroups.unique-name.name'), { target: { value: 'acme' } });
    fireEvent.click(screen.getByTestId('workgroups.unique-name.confirm'));
    await waitFor(() => expect(puts(made)).toHaveLength(1));
    await back();
    fireEvent.click(screen.getByTestId('workgroups.unique-name.open'));
    const input = screen.getByTestId('workgroups.unique-name.name');
    expect(input).toHaveValue('labs');
    fireEvent.change(input, { target: { value: 'labs-new' } });
    release();
    await waitFor(() => expect(orgNames(made.app.store.getState().me.profile, org).current).toBe('acme'));
    await act(async () => undefined);
    expect(screen.getByTestId('workgroups.unique-name.name')).toHaveValue('labs-new');
    expect(puts(made)).toEqual([`/v1/orgs/${org}/unique-name`]);
    expect(orgNames(made.app.store.getState().me.profile, other).current).toBe('labs');
  });
});
