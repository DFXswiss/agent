// The unique name of an organization in the address of the real app (ADR-2813, 06-web.md section 2.4): shell, screens and
// `AppSession` in jsdom with the app's own router over the browser's history. The address and every link carry the
// name, the app and its requests the ID; an org the user does not belong to is "not found", named by ID or by name.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { appRoutes, createAppRouter } from '../../src/ui/router';
import { App } from '../../src/ui/shell/App';
import { HubFailure, ORIGIN } from '../core/account/hub';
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
    // the ID alone reads the user's own profile once: the org may have been joined in another browser
    await waitFor(() => expect(profileReads(made)).toBe(1));
  });

  it('asks for nothing at all for a name', async () => {
    const { made } = await signedIn({ unique_name: 'dfx', former_names: [] });
    const router = open(made, '/o/dfx/workgroups');
    await screen.findByTestId('workgroups.screen');
    const before = profileReads(made);
    await act(async () => router.navigate('/o/nobody/pulls'));
    await screen.findByTestId('notfound.page');
    expect(profileReads(made)).toBe(before);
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
