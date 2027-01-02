// "With your GitHub account" on the page of a pull request in jsdom (ADR-3726, `ui/personacts`): the person's right, one
// button per act GitHub would take, every condition listed before one goes past it, the refusal that names more, the
// newest acts, the runs of the branch and the start of a workflow - against the simulated routes, in both languages.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type Envelope, openRequest } from '../../src/core/crypto/request';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import de from '../../src/core/i18n/lazy/acts.de.json';
import en from '../../src/core/i18n/lazy/acts.en.json';
import { HubError } from '../../src/core/net/signedFetch';
import { ACT_FAILURES, nameAccount, PROOF_MS } from '../../src/core/personacts/acts';
import { frames } from '../../src/core/store/slices/repos';
import { ASK_MS, EVERY_MS, PersonActs, WAITING_MS } from '../../src/ui/personacts/PersonActs';
import { OWN } from '../../src/ui/personacts/words';
import { FollowUps } from '../../src/ui/shell/FollowUps';
import { PullDeepLinkAllScreen } from '../../src/ui/screens/github-pull/PullDeepLinkScreen';
import {
  ACT_ID,
  actRow,
  actsPage,
  actsRoute,
  connectAccount,
  HEAD,
  NODE,
  outside,
  PULL,
  pullsRoute,
  right,
  run,
  runsRoute,
  shortActs,
  unreadPage,
  withExecutor,
  withProof,
} from '../core/personacts/acts-hub';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

const SECOND = '0190f000-0000-7000-8000-0000000000f2';

async function shown(
  answer: unknown | (() => unknown),
  {
    orgs = 1,
    unopened = false,
    locale = 'en' as 'en' | 'de',
    onPlaces = undefined as ((places: unknown) => void) | undefined,
    account = 'device_flow' as string | null,
    /** What the page asks for at once, set up before it is opened: it asks for it once per visit. */
    before = undefined as ((t: TaskWorld) => unknown) | undefined,
  } = {},
) {
  const t = await taskWorld();
  if (account !== null) await connectAccount(t, account);
  const ids = [t.org, SECOND].slice(0, orgs);
  act(() =>
    t.store.update('me', (me) => ({
      ...me,
      profile: { orgs: ids.map((org) => ({ org_id: org, role: 'admin', private: false, default_wg: t.wg })) },
    })),
  );
  // a connection whose record does not open here
  if (unopened) t.client.on('GET /v1/me/credentials/github', () => ({ record: null }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET ${actsRoute(t)}`, typeof answer === 'function' ? (answer as () => unknown) : () => answer);
  await before?.(t);
  mount(t, [{ path: '/', element: <PersonActs pull={PULL} {...(onPlaces && { onPlaces })} /> }], '/', locale);
  return t;
}
/** `shown` for a pull request whose last read by the hub is over: the page asks for a new one at once, answered alike. */
const shownOutside = (page: unknown) =>
  shown(page, { before: (world) => world.client.on(pullsRoute(world), () => page) });
const reads = (t: TaskWorld) => t.client.of(`GET ${actsRoute(t)}`).length;
const orders = (t: TaskWorld) =>
  t.client.of(`POST ${actsRoute(t)}`).map((call) => call.body as Record<string, unknown>);

describe('the words', () => {
  it('are there in both languages for every code of their own and every failure of an act', () => {
    for (const code of [...OWN, ...ACT_FAILURES])
      for (const words of [en, de] as Record<string, string>[]) expect(words[`reason.${code}`], code).toBeTruthy();
    expect(Object.keys(de)).toEqual(Object.keys(en));
  });

  it('say of the refusal of a session that it is of the session, not of every agent', () => {
    // the hub refuses with this code only what the agent of a session asks for (`agent_hub/personacts/routes.py`)
    expect(en['reason.mode_needs_instruction']).toBe('An agent acting as a session does not do this here.');
    expect(de['reason.mode_needs_instruction']).toBe('Ein Agent, der als Sitzung handelt, macht das hier nicht.');
  });
});

describe('the section', () => {
  it('names the right and offers one button per act GitHub would take', async () => {
    const t = await shown(actsPage());
    expect(await screen.findByTestId('acts.right')).toHaveTextContent('Administrator');
    expect(screen.getByTestId('acts')).toHaveAttribute('data-org', t.org);
    const buttons = within(screen.getByTestId('acts.offered')).getAllByRole('button');
    expect(buttons.map((button) => button.textContent)).toEqual([
      'Merge despite open conditions (2)',
      'Approve',
      'Close',
    ]);
    // the wrong state shows nothing: neither "Mark as ready" nor "Reopen", also not as impossible
    expect(screen.queryByTestId('acts.held.ready')).toBeNull();
    expect(screen.queryByTestId('acts.held.reopen')).toBeNull();
    expect(screen.queryByTestId('acts.newest')).toBeNull();
  });

  it('says why GitHub would refuse an act, and the missing right once', async () => {
    const conflict = { act: 'merge', refusal: 'not_mergeable', conditions: [] };
    await shown(actsPage({ acts: [conflict] }));
    expect(await screen.findByTestId('acts.held.merge')).toHaveAttribute('data-reason', 'not_mergeable');
    expect(screen.getByTestId('acts.held.merge')).toHaveTextContent('Merge: not possible');
    expect(screen.queryByTestId('acts.offered')).toBeNull();
    cleanup();
    const unread = right({ role: null, read_at: null, reason: 'right_unread' });
    await shown(actsPage({ right: unread, acts: [{ ...conflict, refusal: 'right_unread' }] }), { unopened: true });
    expect(await screen.findByTestId('acts.right')).toHaveTextContent('up to two minutes');
    expect(screen.queryByTestId('acts.held.merge')).toBeNull();
  });

  it('is not there where the hub takes no name of a pull request, and is not asked again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await shown(() => {
      throw new HubError('not_found', 404);
    });
    await waitFor(() => expect(reads(t)).toBe(1));
    await act(async () => vi.advanceTimersByTimeAsync(2 * EVERY_MS));
    expect(reads(t)).toBe(1);
    expect(screen.queryByTestId('acts')).toBeNull();
  });

  it('appears by the live frame alone once the hub knows the pull request, and says nothing of a failed read before', async () => {
    // red on the old state: the first 404 was kept until the page was opened anew
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let answer = (): unknown => {
      throw new HubError('not_found', 404);
    };
    const t = await shown(() => answer());
    const frame = () => act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(1));
    await act(async () => undefined);
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    frame();
    await waitFor(() => expect(reads(t)).toBe(2));
    await act(async () => undefined);
    expect(screen.queryByTestId('acts')).toBeNull();
    answer = () => {
      throw new HubError('not_found', 404);
    };
    // many frames ask the hub for no read of its own again before `ASK_MS`
    frame();
    await waitFor(() => expect(reads(t)).toBe(3));
    await act(async () => undefined);
    expect(t.client.of(pullsRoute(t))).toHaveLength(1);
    await act(async () => vi.advanceTimersByTimeAsync(ASK_MS));
    expect(reads(t)).toBe(3);
    frame();
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(2));
    await act(async () => undefined);
    answer = () => actsPage();
    frame();
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
  });

  it('is tried again by the timer when the read of the live frame after a 404 failed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let answer = (): unknown => {
      throw new HubError('not_found', 404);
    };
    const t = await shown(() => answer());
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(1));
    await act(async () => undefined);
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(reads(t)).toBe(2));
    await act(async () => undefined);
    expect(screen.queryByTestId('acts')).toBeNull();
    answer = () => actsPage();
    await act(async () => vi.advanceTimersByTimeAsync(EVERY_MS));
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
  });

  it('keeps the newer answer when the request for a read ends after it', async () => {
    let answer = (): unknown => {
      throw new HubError('not_found', 404);
    };
    let named: (page: unknown) => void = () => undefined;
    const t = await shown(() => answer(), {
      before: (world) => world.client.on(pullsRoute(world), () => new Promise((resolve) => (named = resolve))),
    });
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(1));
    answer = () => actsPage();
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
    await act(async () => named(unreadPage()));
    expect(screen.getByTestId('acts.offered')).toBeVisible();
    expect(screen.queryByTestId('acts.outside')).toBeNull();
  });

  it('shows what the request for a read answers when a read beside it failed', async () => {
    // red on the old state: the failed read was the newer one, so the good answer was dropped
    let answer = (): unknown => {
      throw new HubError('not_found', 404);
    };
    let named: (page: unknown) => void = () => undefined;
    const t = await shown(() => answer(), {
      before: (world) => world.client.on(pullsRoute(world), () => new Promise((resolve) => (named = resolve))),
    });
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(1));
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(reads(t)).toBe(2));
    await act(async () => undefined);
    expect(screen.queryByTestId('acts.failed')).toBeNull();
    answer = () => actsPage();
    await act(async () => named(actsPage()));
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
    expect(reads(t)).toBe(2);
  });

  it.each(['fails', 'hangs'])(
    'is tried again by the timer when the read of a live frame %s beside a request that finds nothing',
    async (how) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let answer = (): unknown => {
        throw new HubError('not_found', 404);
      };
      let refuse: (error: Error) => void = () => undefined;
      const t = await shown(() => answer(), {
        before: (world) =>
          world.client.on(pullsRoute(world), () => new Promise((_resolve, reject) => (refuse = reject))),
      });
      await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(1));
      answer = () => {
        if (how === 'hangs') return new Promise(() => undefined);
        throw new HubError('unavailable', 503);
      };
      act(() => frames.pulls(t.store, { org_id: t.org }));
      await waitFor(() => expect(reads(t)).toBe(2));
      await act(async () => undefined);
      await act(async () => refuse(new HubError('not_found', 404)));
      expect(screen.queryByTestId('acts')).toBeNull();
      answer = () => actsPage();
      await act(async () => vi.advanceTimersByTimeAsync(EVERY_MS));
      expect(await screen.findByTestId('acts.offered')).toBeVisible();
    },
  );

  it('keeps the newest answer when an older one arrives late', async () => {
    const none = () => {
      throw new HubError('not_found', 404);
    };
    let answer: () => unknown = none;
    let named: (page: unknown) => void = () => undefined;
    const t = await shown(() => answer(), {
      before: (world) => world.client.on(pullsRoute(world), () => new Promise((resolve) => (named = resolve))),
    });
    const frame = () => act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(1));
    // a read beside the request finds nothing yet and leaves the word to it
    frame();
    await waitFor(() => expect(reads(t)).toBe(2));
    await act(async () => undefined);
    await act(async () => named(unreadPage()));
    expect(await screen.findByTestId('acts.outside')).toHaveAttribute('data-state', 'waiting');
    let late: (page: unknown) => void = () => undefined;
    answer = () => new Promise((resolve) => (late = resolve));
    const before = reads(t);
    frame();
    await waitFor(() => expect(reads(t)).toBeGreaterThan(before));
    answer = () => actsPage();
    frame();
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
    await act(async () => late(unreadPage()));
    expect(screen.getByTestId('acts.offered')).toBeVisible();
    expect(screen.queryByTestId('acts.outside')).toBeNull();
  });

  it('says a failed read, and reads again', async () => {
    let fails = true;
    await shown(() => {
      if (fails) throw new HubError('unavailable', 503);
      return actsPage();
    });
    expect(await screen.findByTestId('acts.failed')).toHaveTextContent('could not be read');
    fails = false;
    fireEvent.click(screen.getByTestId('acts.retry'));
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
  });

  it('names the organization to a person with several, and hands the workgroup of a release to the page', async () => {
    const places = vi.fn();
    let wg: string | null = null;
    const t = await shown(() => actsPage({ release_wg: wg }), { orgs: 2, onPlaces: places });
    await screen.findByTestId('acts');
    // the second organization does not keep the pull request
    expect(screen.getAllByTestId('acts')).toHaveLength(1);
    expect(places).not.toHaveBeenCalled();
    const click = async () => {
      fireEvent.click(await screen.findByTestId('acts.do.close'));
      fireEvent.click(await screen.findByTestId('acts.dialog.cancel'));
    };
    wg = t.wg;
    await click(); // the closed dialog reads again
    await waitFor(() => expect(places).toHaveBeenLastCalledWith([{ org: t.org, wg: t.wg }]));
    wg = null;
    await click();
    await waitFor(() => expect(places).toHaveBeenLastCalledWith([]));
    expect(places).toHaveBeenCalledTimes(2);
  });

  it('names the connected account, reads the right again, and drops an answer after it was left', async () => {
    const unknown = right({ account_id: null, role: null, read_at: null, reason: 'account_unknown' });
    let known = false;
    let late: ((answer: unknown) => void) | null = null;
    const t = await taskWorld();
    await connectAccount(t);
    t.client.on('PUT /v1/me/github-account', () => {
      known = true;
      return {};
    });
    act(() =>
      t.store.update('me', (me) => ({
        ...me,
        profile: { orgs: [{ org_id: t.org, role: 'admin', private: false, default_wg: t.wg }] },
      })),
    );
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage(known ? {} : { right: unknown, acts: [] }));
    const page = () => mount(t, [{ path: '/', element: <PersonActs pull={PULL} /> }], '/');
    page();
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
    expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(1);
    cleanup();
    // opened anew, it names the account again: the person may have connected another one since
    const before = reads(t);
    page();
    await waitFor(() => expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(2));
    await act(async () => undefined);
    expect(reads(t)).toBe(before + 1);
    cleanup();
    t.client.on(`GET ${actsRoute(t)}`, () => new Promise((resolve) => (late = resolve)));
    page();
    await waitFor(() => expect(late).not.toBeNull());
    cleanup();
    await act(async () => late!(actsPage()));
    expect(screen.queryByTestId('acts')).toBeNull();
  });

  it("never shows the right of an operator's account as the person's own, and offers the connection", async () => {
    // red on the old state: "Administrator" stood there, with acts that all ended as not connected
    const t = await shown(actsPage(), { account: 'operator' });
    await nameAccount(t.context);
    expect(await screen.findByTestId('acts.connect')).toHaveAttribute('href', '/settings/connections');
    expect(screen.getByTestId('acts.right')).toHaveTextContent('A release does not need one');
    expect(screen.getByTestId('acts')).not.toHaveTextContent('Administrator');
    expect(screen.queryByTestId('acts.offered')).toBeNull();
    expect(screen.queryByTestId('acts.branch')).toBeNull();
    expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(0);
  });

  it('says no right of an account it cannot tell to be of the person', async () => {
    await shown(actsPage(), { unopened: true });
    expect(await screen.findByTestId('acts.offered')).toBeVisible();
    expect(screen.getByTestId('acts')).not.toHaveTextContent('Administrator');
    expect(screen.queryByTestId('acts.connect')).toBeNull();
  });

  it('names the own account in place of another one the hub still knows', async () => {
    // red on the old state: the other account's right stood there as the person's own until the hub had read the new one
    const t = await shown(actsPage({ right: right({ account_id: 7 }) }));
    expect(await screen.findByTestId('acts.right')).toHaveTextContent('in the background');
    expect(screen.getByTestId('acts')).not.toHaveTextContent('Administrator');
    expect(screen.queryByTestId('acts.offered')).toBeNull();
    // nor the runs: an act with the other account's number is refused
    expect(screen.queryByTestId('acts.branch')).toBeNull();
    await waitFor(() =>
      expect(t.client.of('PUT /v1/me/github-account').map((call) => call.body)).toEqual([{ account_id: 42 }]),
    );
  });

  it('leaves no place for failed steps while none failed', async () => {
    mount(await taskWorld(), [{ path: '/', element: <FollowUps /> }], '/');
    expect(screen.queryByTestId('shell.followups')).toBeNull();
  });

  it('keeps the acts it shows when the hub does not take the name of the account', async () => {
    const t = await shown(actsPage(), {
      before: (world) =>
        world.client.on('PUT /v1/me/github-account', () => {
          throw new HubError('unavailable', 503);
        }),
    });
    await waitFor(() => expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.getByTestId('acts.right')).toHaveTextContent('Administrator');
    expect(screen.getByTestId('acts.offered')).toBeVisible();
    expect(screen.queryByTestId('acts.failed')).toBeNull();
    // the shell names it with its reason (`FollowUps`)
    expect(t.store.getState().followups.failed).toMatchObject([{ kind: 'account', code: 'unavailable' }]);
    // nothing new to read, and one try per visit
    expect(reads(t)).toBe(1);
    expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(1);
  });

  it('leads a person without an account to the connection', async () => {
    const unknown = right({ account_id: null, role: null, read_at: null, reason: 'account_unknown' });
    const t = await shown(actsPage({ right: unknown, acts: [] }), { account: null });
    expect(await screen.findByTestId('acts.connect')).toHaveAttribute('href', '/settings/connections');
    expect(screen.getByTestId('acts.right')).toHaveTextContent('No GitHub account of yours is connected');
    expect(t.client.of('GET /v1/me/credentials/github')).toHaveLength(1);
    cleanup();
    // a record that does not open here says nothing
    const other = await taskWorld();
    act(() =>
      other.store.update('me', (me) => ({
        ...me,
        profile: { orgs: [{ org_id: other.org, role: 'admin', private: false, default_wg: other.wg }] },
      })),
    );
    other.client.on(`GET ${actsRoute(other)}`, () => actsPage({ right: unknown, acts: [] }));
    other.client.on('GET /v1/me/credentials/github', () => ({ record: null }));
    mount(other, [{ path: '/', element: <PersonActs pull={PULL} /> }], '/');
    expect(await screen.findByTestId('acts.right')).toHaveTextContent('in the background');
    expect(screen.queryByTestId('acts.connect')).toBeNull();
  });
});

describe('a pull request whose repository the hub does not keep', () => {
  it('is named once, says that it is read, and then shows the acts without the runs', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let page: unknown = null;
    const t = await shown(() => {
      if (page === null) throw new HubError('not_found', 404);
      return page;
    });
    t.client.on(pullsRoute(t), () => (page = unreadPage()));
    expect(await screen.findByTestId('acts.outside')).toHaveTextContent('reads the pull request and your right');
    expect(t.client.of(pullsRoute(t)).map((call) => call.body)).toEqual([{ ...PULL, conditions: 10 }]);
    expect(screen.queryByTestId('acts.offered')).toBeNull();
    const merge = { act: 'merge', refusal: null, conditions: ['draft', 'github_unread'] };
    page = actsPage({ draft: true, acts: [merge], outside: outside() });
    await act(async () => vi.advanceTimersByTimeAsync(WAITING_MS + 1));
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    expect(screen.getByTestId('acts.dialog.conditions')).toHaveTextContent("GitHub's own rules");
    fireEvent.click(screen.getByTestId('acts.dialog.cancel'));
    expect(screen.queryByTestId('acts.branch')).toBeNull();
    expect(t.client.of(pullsRoute(t))).toHaveLength(1);
    // while the page stays open the hub reads it again now and then
    await act(async () => vi.advanceTimersByTimeAsync(ASK_MS + EVERY_MS));
    await waitFor(() => expect(t.client.of(pullsRoute(t))).toHaveLength(2));
  });

  it('says when GitHub does not show it and when GitHub did not answer', async () => {
    for (const [outcome, words] of [
      ['unknown', 'GitHub does not show this pull request'],
      ['unread', 'GitHub did not answer'],
    ] as const) {
      const page = unreadPage({ outcome, waiting: false });
      const t = await shown(page);
      t.client.on(pullsRoute(t), () => page);
      await waitFor(() => expect(screen.getByTestId('acts.outside')).toHaveTextContent(words));
      expect(screen.getByTestId('acts.outside')).toHaveAttribute('data-state', outcome);
      cleanup();
    }
  });

  it('is said by the organizations that see it alone, to a person with several', async () => {
    const t = await shown(unreadPage({ outcome: 'unknown', waiting: false }), { orgs: 2 });
    t.client.on(pullsRoute(t), () => unreadPage({ outcome: 'unknown', waiting: false }));
    await waitFor(() => expect(reads(t)).toBeGreaterThan(0));
    await waitFor(() => expect(screen.queryByTestId('acts')).toBeNull());
  });

  it('says once that no account is connected, whatever the number of organizations', async () => {
    // red on the old state: every organization had a card of its own that said the same of the person
    const unknown = right({ account_id: null, role: null, read_at: null, reason: 'account_unknown' });
    const bare = { ...unreadPage(), right: unknown };
    const second = `/v1/orgs/${SECOND}/person-acts`;
    const before = (world: TaskWorld) => world.client.on(`GET ${second}`, () => bare);
    for (const orgs of [1, 2]) {
      const t = await shown(bare, { orgs, account: null, before });
      expect(await screen.findByTestId('acts.connect')).toHaveAttribute('href', '/settings/connections');
      await waitFor(() => expect(t.client.of(`GET ${second}`)).toHaveLength(orgs - 1));
      await act(async () => undefined);
      expect(screen.getAllByTestId('acts')).toHaveLength(1);
      expect(screen.getByTestId('acts')).toHaveTextContent('No GitHub account of yours is connected');
      expect(screen.getByTestId('acts')).not.toHaveAttribute('data-org');
      expect(screen.queryByTestId('acts.outside')).toBeNull();
      cleanup();
    }
    // the card of an organization that keeps the pull request says it, so no other one does
    const t = await shown(actsPage({ right: unknown, acts: [] }), { orgs: 2, account: null, before });
    await waitFor(() => expect(screen.getByTestId('acts')).toHaveAttribute('data-org', t.org));
    await waitFor(() => expect(t.client.of(`GET ${second}`)).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.getAllByTestId('acts')).toHaveLength(1);
    expect(screen.getAllByTestId('acts.connect')).toHaveLength(1);
  });

  it('says on the card of each organization that keeps the pull request that no account is connected', async () => {
    const kept = actsPage({
      right: right({ account_id: null, role: null, read_at: null, reason: 'account_unknown' }),
      acts: [],
    });
    const before = (world: TaskWorld) => world.client.on(`GET /v1/orgs/${SECOND}/person-acts`, () => kept);
    const t = await shown(kept, { orgs: 2, account: null, before });
    await waitFor(() => expect(screen.getAllByTestId('acts.connect')).toHaveLength(2));
    expect(screen.getAllByTestId('acts').map((card) => card.dataset.org)).toEqual([t.org, SECOND]);
  });

  it('names the way that works for every act on a pull request into a release base', async () => {
    const acts = ['merge', 'ready'].map((name) => ({ act: name, refusal: 'release_base', conditions: [] }));
    await shown(actsPage({ base: 'main', acts, outside: outside({ waiting: true }) }));
    for (const name of ['merge', 'ready'])
      expect(await screen.findByTestId(`acts.held.${name}`)).toHaveTextContent('Use GitHub for this pull request.');
    expect(screen.queryByTestId('acts.offered')).toBeNull();
  });

  it('runs a run again by its ID, all jobs or the failed ones, says what came of it, and starts none', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await shownOutside(actsPage({ outside: outside() }));
    await withExecutor(t);
    const waits = actRow(t.me.id, { act: 'rerun', head_sha: null, passed_over: ['run_unread'] });
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: waits }));
    fireEvent.click(await screen.findByTestId('acts.outside.runs.toggle'));
    const all = await screen.findByTestId('acts.outside.again');
    const failed = screen.getByTestId('acts.outside.failed');
    for (const wrong of ['', '0', '7x', '-7', '9'.repeat(16)]) {
      fireEvent.change(screen.getByTestId('acts.run_id'), { target: { value: wrong } });
      expect(all).toBeDisabled();
      expect(failed).toBeDisabled();
    }
    fireEvent.change(screen.getByTestId('acts.run_id'), { target: { value: ' 99 ' } });
    fireEvent.click(all);
    expect(screen.getByTestId('acts.dialog.target')).toHaveTextContent('dfxswiss/agent: #99');
    expect(screen.getByTestId('acts.dialog.conditions')).toHaveTextContent('knows neither the run nor your right');
    expect(screen.queryByTestId('acts.dialog.base')).toBeNull();
    expect(orders(t)).toHaveLength(0); // nothing is ordered before the confirmation
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    expect(await screen.findByTestId('acts.outside.made')).toHaveTextContent('Being written');
    t.client.on(`GET ${actsRoute(t)}/${ACT_ID}`, () => ({
      act: { ...waits, state: 'failed', outcome: 'act_no_access' },
    }));
    await act(async () => vi.advanceTimersByTimeAsync(WAITING_MS + 1));
    await waitFor(() => expect(screen.getByTestId('acts.outside.made')).toHaveTextContent('has no access to do this'));
    fireEvent.click(screen.getByTestId('acts.outside.failed'));
    expect(screen.getByTestId('acts.dialog.confirm')).toHaveTextContent('Run failed jobs again');
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(orders(t)).toHaveLength(2));
    const order = { act: 'rerun', repo: 'dfxswiss/agent', run_id: 99, passed_over: ['run_unread'] };
    expect(orders(t)[0]).toMatchObject(order);
    expect(orders(t)[0]).not.toHaveProperty('failed_only');
    expect(orders(t)[1]).toMatchObject({ ...order, failed_only: true });
    // no start of a workflow, and no list the hub does not have
    expect(screen.queryByTestId('acts.dispatch')).toBeNull();
    expect(t.client.of(runsRoute(t))).toHaveLength(0);
  });

  it('keeps a run asked for as being written when its read fails, and says what came of it at the next one', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const t = await shownOutside(actsPage({ outside: outside() }));
    await withExecutor(t);
    const waits = actRow(t.me.id, { act: 'rerun', head_sha: null, passed_over: ['run_unread'] });
    const route = `GET ${actsRoute(t)}/${ACT_ID}`;
    let fails = true;
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: waits }));
    t.client.on(route, () => {
      if (fails) throw new HubError('unavailable', 503);
      return { act: { ...waits, state: 'done', outcome: 'done' } };
    });
    fireEvent.click(await screen.findByTestId('acts.outside.runs.toggle'));
    fireEvent.change(await screen.findByTestId('acts.run_id'), { target: { value: '99' } });
    fireEvent.click(screen.getByTestId('acts.outside.again'));
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    expect(await screen.findByTestId('acts.outside.made')).toHaveTextContent('Being written');
    await act(async () => vi.advanceTimersByTimeAsync(WAITING_MS + 1));
    await waitFor(() => expect(t.client.of(route).length).toBeGreaterThan(0));
    await act(async () => undefined);
    expect(screen.getByTestId('acts.outside.made')).toHaveTextContent('Being written');
    fails = false;
    await act(async () => vi.advanceTimersByTimeAsync(WAITING_MS + 1));
    await waitFor(() => expect(screen.getByTestId('acts.outside.made')).toHaveTextContent('Written on GitHub'));
  });

  it('names no account that writes while neither the hub nor the page knows one', async () => {
    const unknown = right({ account_id: null, role: null, read_at: null, reason: 'account_unknown' });
    const page = actsPage({ right: unknown, acts: [], outside: outside() });
    await shown(page, { unopened: true, before: (world) => world.client.on(pullsRoute(world), () => page) });
    fireEvent.click(await screen.findByTestId('acts.outside.runs.toggle'));
    fireEvent.change(await screen.findByTestId('acts.run_id'), { target: { value: '99' } });
    fireEvent.click(screen.getByTestId('acts.outside.again'));
    expect(screen.getByTestId('acts.dialog.target')).toHaveTextContent('dfxswiss/agent: #99');
    expect(screen.queryByTestId('acts.account')).toBeNull();
  });

  it('closes the confirmation with the act the hub answered, once, also after a refusal', async () => {
    // red on the old state: the click still held an act of null, so the dialog stayed busy after the order was made
    const t = await shownOutside(actsPage({ outside: outside() }));
    await withExecutor(t);
    const made = actRow(t.me.id, { act: 'rerun', head_sha: null, passed_over: ['run_unread'] });
    const answers: ((answer: () => unknown) => void)[] = [];
    const later = () => new Promise<() => unknown>((resolve) => void answers.push(resolve));
    t.client.on(`POST ${actsRoute(t)}`, async () => (await later())());
    fireEvent.click(await screen.findByTestId('acts.outside.runs.toggle'));
    fireEvent.change(await screen.findByTestId('acts.run_id'), { target: { value: '99' } });
    fireEvent.click(screen.getByTestId('acts.outside.again'));
    const confirm = () => screen.getByTestId('acts.dialog.confirm');
    const ordered = async (count: number) => {
      fireEvent.click(confirm());
      fireEvent.click(confirm()); // while the first click runs
      await waitFor(() => expect(answers).toHaveLength(count));
      expect(confirm()).toBeDisabled();
      expect(orders(t)).toHaveLength(count);
    };
    await ordered(1);
    const refused = () => {
      throw new HubError('conflict', 409, { reason: 'account_changed' });
    };
    await act(async () => answers[0]!(refused));
    expect(await screen.findByTestId('acts.dialog.error')).toHaveTextContent(en['reason.account_changed']);
    expect(screen.queryByTestId('acts.outside.made')).toBeNull();
    expect(confirm()).toBeEnabled();
    await ordered(2);
    await act(async () => answers[1]!(() => ({ act: made })));
    expect(await screen.findByTestId('acts.outside.made')).toHaveTextContent('Being written');
    expect(screen.queryByTestId('acts.dialog')).toBeNull();
    expect(orders(t)).toHaveLength(2);
  });

  it('names a method only a rule excludes as a condition of that method, and orders it', async () => {
    const merge = { act: 'merge', refusal: null, conditions: ['github_blocked'] };
    const read = outside({ methods: ['merge', 'squash', 'rebase'], method: 'squash', ruled: ['merge'] });
    const t = await shownOutside(actsPage({ acts: [merge], outside: read }));
    await withExecutor(t);
    const codes = () => screen.getAllByTestId('acts.dialog.conditions.item').map((item) => item.dataset.code);
    const choose = (value: string) => fireEvent.change(screen.getByTestId('acts.dialog.method'), { target: { value } });
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    expect(codes()).toEqual(['github_blocked']);
    choose('merge');
    expect(codes()).toEqual(['github_blocked', 'method_ruled']);
    expect(screen.getByTestId('acts.dialog.conditions')).toHaveTextContent('excludes this merge method');
    expect(screen.getByTestId('acts.dialog.confirm')).toHaveTextContent('(2)');
    // the hub knows by now that the rule changed: the refusal names what holds this method
    t.client.on(`POST ${actsRoute(t)}`, () => {
      throw new HubError('conflict', 409, { reason: 'conditions_changed', open_conditions: ['method_ruled'] });
    });
    choose('rebase');
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(codes()).toEqual(['method_ruled']));
    choose('squash');
    expect(screen.queryByTestId('acts.dialog.conditions')).toBeNull();
    choose('merge');
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id) }));
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('acts.dialog')).toBeNull());
    expect(orders(t).at(-1)).toMatchObject({ method: 'merge', passed_over: ['method_ruled'] });
  });

  describe('for an account GitHub has not confirmed', () => {
    const unproven = right({ role: null, read_at: null, reason: 'account_unconfirmed' });
    /** The page before and after the proof, which the executor answers with `valid`. */
    const start = async (valid: boolean) => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let page = { ...unreadPage(), right: unproven };
      let taken: string[] = [];
      const before = async (world: TaskWorld) => {
        const { device } = await withExecutor(world);
        taken = withProof(world, device, valid);
        world.client.on(pullsRoute(world), () => page);
      };
      const t = await shown(() => page, { before });
      return { t, taken, turn: (next: typeof page) => (page = next) };
    };

    it('has the executor ask GitHub once, and shows the pull request after it', async () => {
      const { taken, turn } = await start(true);
      expect(await screen.findByTestId('acts.outside')).toHaveAttribute('data-state', 'waiting');
      await waitFor(() => expect(taken).toEqual(['credential.check']));
      turn(actsPage({ outside: outside() }) as never);
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      expect(await screen.findByTestId('acts.offered')).toBeVisible();
      expect(taken).toHaveLength(1);
    });

    it('asks GitHub once for all organizations, and each names the pull request again after it', async () => {
      // red on the old state: every section sent a check of its own
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let taken: string[] = [];
      let page = { ...unreadPage({ waiting: false }), right: unproven };
      const second = `/v1/orgs/${SECOND}/person-`;
      const before = async (world: TaskWorld) => {
        world.client.on(`GET ${second}acts`, () => page);
        for (const route of [pullsRoute(world), `POST ${second}pulls`]) world.client.on(route, () => page);
        const { device } = await withExecutor(world);
        taken = withProof(world, device, true);
      };
      const t = await shown(() => page, { orgs: 2, before });
      const named = () => [pullsRoute(t), `POST ${second}pulls`].map((route) => t.client.of(route).length);
      await waitFor(() => expect(taken).toHaveLength(1));
      expect(screen.getAllByTestId('acts')).toHaveLength(2);
      expect(named()).toEqual([1, 1]);
      page = { ...unreadPage({ waiting: false }), right: right() };
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      await waitFor(() => expect(named()).toEqual([2, 2]));
      expect(taken).toEqual(['credential.check']);
    });

    it('keeps no answer of a check that ended: a section that needs one later has GitHub asked anew', async () => {
      // red on the old state: the page kept what came of the first check, and the later section took it over
      vi.useFakeTimers({ shouldAdvanceTime: true });
      let taken: string[] = [];
      let later = { ...unreadPage(), right: right() };
      const second = `/v1/orgs/${SECOND}/person-`;
      const page = { ...unreadPage(), right: unproven };
      const before = async (world: TaskWorld) => {
        world.client.on(`GET ${second}acts`, () => later);
        const { device } = await withExecutor(world);
        taken = withProof(world, device, false);
      };
      await shown(() => page, { orgs: 2, before });
      await waitFor(() => expect(taken).toHaveLength(1));
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      expect(await screen.findByTestId('acts.connect')).toBeVisible();
      later = { ...unreadPage(), right: unproven };
      await act(async () => vi.advanceTimersByTimeAsync(WAITING_MS + 1));
      await waitFor(() => expect(taken).toEqual(['credential.check', 'credential.check']));
    });

    it('says that nothing is shown without it, and leads to the connection', async () => {
      const { taken } = await start(false);
      await waitFor(() => expect(taken).toHaveLength(1));
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      expect(await screen.findByTestId('acts.connect')).toHaveAttribute('href', '/settings/connections');
      expect(screen.getByTestId('acts.right')).toHaveTextContent('GitHub did not confirm the connected account');
      expect(screen.queryByTestId('acts.outside')).toBeNull();
      // one try per visit: a page that stays open asks GitHub nothing again and again
      await act(async () => vi.advanceTimersByTimeAsync(2 * EVERY_MS));
      expect(taken).toHaveLength(1);
    });

    it('leads to the connection also when the check itself fails', async () => {
      const page = { ...unreadPage(), right: unproven };
      const before = (world: TaskWorld) => {
        world.client.on(pullsRoute(world), () => page);
        world.client.on('GET /v1/me/devices', () => {
          throw new HubError('unavailable', 503);
        });
      };
      const t = await shown(page, { before });
      expect(await screen.findByTestId('acts.connect')).toHaveAttribute('href', '/settings/connections');
      expect(screen.getByTestId('acts.right')).toHaveTextContent('GitHub did not confirm the connected account');
      expect(t.client.of('POST /v1/device-requests')).toHaveLength(0);
    });

    it('has GitHub asked anew on a page opened again while the check of the page left still runs', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      const t = await taskWorld();
      await connectAccount(t);
      act(() =>
        t.store.update('me', (me) => ({
          ...me,
          profile: { orgs: [{ org_id: t.org, role: 'admin', private: false, default_wg: t.wg }] },
        })),
      );
      let page = { ...unreadPage(), right: unproven };
      t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
      t.client.on(`GET ${actsRoute(t)}`, () => page);
      t.client.on(pullsRoute(t), () => page);
      const { device } = await withExecutor(t);
      const taken = withProof(t, device, true);
      const routes = [
        { path: '/', element: <PersonActs pull={PULL} /> },
        { path: '/other', element: <p>Another page</p> },
      ];
      const { router } = mount(t, routes, '/');
      await waitFor(() => expect(taken).toHaveLength(1));
      await act(() => router.navigate('/other'));
      expect(screen.queryByTestId('acts')).toBeNull();
      await act(() => router.navigate('/'));
      // the page does not wait for the check of the one that was left
      await waitFor(() => expect(taken).toEqual(['credential.check', 'credential.check']));
      page = actsPage({ outside: outside() }) as never;
      await act(async () => vi.advanceTimersByTimeAsync(PROOF_MS + 1));
      expect(await screen.findByTestId('acts.offered')).toBeVisible();
      expect(taken).toHaveLength(2);
    });
  });
});

describe('an act', () => {
  it('lists every condition, goes past them with one click, and is read again until it is written', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let newest: unknown[] = [];
    const t = await shown(() => actsPage({ newest }));
    await withExecutor(t);
    const conditions = ['checks_running', 'failed: platform / unit'];
    t.client.on(`POST ${actsRoute(t)}`, () => {
      newest = [actRow(t.me.id, { passed_over: conditions })];
      return { act: newest[0] };
    });
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    const dialog = await screen.findByTestId('acts.dialog');
    expect(screen.getByTestId('acts.dialog.target')).toHaveTextContent(`dfxswiss/agent#2274 @ ${HEAD.slice(0, 12)}`);
    const items = within(dialog).getAllByTestId('acts.dialog.conditions.item');
    expect(items.map((item) => item.dataset.code)).toEqual(conditions);
    expect(items[1]).toHaveTextContent('platform / unit – Failed');
    expect(screen.getByTestId('acts.dialog.logged')).toHaveTextContent('logged with your name and the time');
    expect(screen.getByTestId('acts.dialog.method')).toHaveValue('squash');
    fireEvent.change(screen.getByTestId('acts.dialog.method'), { target: { value: 'rebase' } });
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    const row = await screen.findByTestId('acts.row');
    expect(orders(t)).toHaveLength(1);
    expect(orders(t)[0]).toMatchObject({
      act: 'merge',
      number: 2274,
      base: 'develop',
      head_sha: HEAD,
      method: 'rebase',
      passed_over: conditions,
    });
    expect(screen.queryByTestId('acts.dialog')).toBeNull();
    expect(row).toHaveTextContent('Being written');
    fireEvent.click(screen.getByTestId('acts.row.passed.toggle'));
    expect(screen.getAllByTestId('acts.row.conditions.item')).toHaveLength(2);
    newest = [actRow(t.me.id, { state: 'done', outcome: 'done' })];
    await act(async () => vi.advanceTimersByTimeAsync(WAITING_MS + 1));
    await waitFor(() => expect(screen.getByTestId('acts.row')).toHaveTextContent('Written on GitHub'));
    // written: it is read at the calm pace again
    const settled = reads(t);
    await act(async () => vi.advanceTimersByTimeAsync(3 * WAITING_MS));
    expect(reads(t)).toBe(settled);
  });

  it('shows the base the order pins, also after the page read another one', async () => {
    // red on the old state: the signed order held the base, and the person never saw it
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let base = 'develop';
    const t = await shown(() => actsPage({ base }));
    await withExecutor(t);
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id, { act: 'close' }) }));
    fireEvent.click(await screen.findByTestId('acts.do.close'));
    expect(screen.getByTestId('acts.dialog.base')).toHaveTextContent('Into develop');
    base = 'release/2';
    const before = reads(t);
    await act(async () => vi.advanceTimersByTimeAsync(EVERY_MS + 1));
    await waitFor(() => expect(reads(t)).toBeGreaterThan(before));
    expect(screen.getByTestId('acts.dialog.base')).toHaveTextContent('Into develop');
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(orders(t)).toHaveLength(1));
    expect(orders(t)[0]).toMatchObject({ act: 'close', base: 'develop' });
    // opened anew, it shows and pins the base the page read since
    fireEvent.click(await screen.findByTestId('acts.do.close'));
    expect(screen.getByTestId('acts.dialog.base')).toHaveTextContent('Into release/2');
  });

  it('names the account that writes, and is refused when another one took its place', async () => {
    const t = await shown(actsPage(), { unopened: true });
    await withExecutor(t);
    t.client.on(`POST ${actsRoute(t)}`, () => {
      throw new HubError('conflict', 409, { reason: 'account_changed' });
    });
    fireEvent.click(await screen.findByTestId('acts.do.close'));
    // the number alone while the person's own record is not open here, its login once it is
    expect(screen.getByTestId('acts.account')).toHaveTextContent('The GitHub account 42 writes this.');
    fireEvent.click(screen.getByTestId('acts.dialog.cancel'));
    await connectAccount(t);
    fireEvent.click(screen.getByTestId('acts.do.close'));
    await waitFor(() =>
      expect(screen.getByTestId('acts.account')).toHaveTextContent('The GitHub account octo-cat writes this.'),
    );
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    expect(await screen.findByTestId('acts.dialog.error')).toHaveTextContent('Another GitHub account of yours');
    expect(orders(t)[0]).toMatchObject({ act: 'close', account_id: 42 });
  });

  it('shows the present conditions when more is open, and asks again', async () => {
    const t = await shown(actsPage());
    await withExecutor(t);
    const open = ['checks_running', 'failed: platform / unit', 'changes_requested'];
    t.client.on(`POST ${actsRoute(t)}`, () => {
      throw new HubError('conflict', 409, { reason: 'conditions_changed', open_conditions: open });
    });
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    fireEvent.click(await screen.findByTestId('acts.dialog.confirm'));
    expect(await screen.findByTestId('acts.dialog.error')).toHaveTextContent('More is open than the list showed');
    expect(screen.getAllByTestId('acts.dialog.conditions.item')).toHaveLength(3);
    expect(screen.getByTestId('acts.dialog.confirm')).toHaveTextContent('(3)');
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id, { passed_over: open }) }));
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('acts.dialog')).toBeNull());
    expect(orders(t).map((body) => (body.passed_over as unknown[]).length)).toEqual([2, 3]);
  });

  it('shows ten conditions at a time and waits until the person opened every page', async () => {
    const names = (count: number) => Array.from({ length: count }, (_, place) => `failed: platform / job-${place}`);
    const conditions = names(12);
    const t = await shown(actsPage({ acts: [{ act: 'merge', refusal: null, conditions }] }));
    await withExecutor(t);
    const open = names(21);
    t.client.on(`POST ${actsRoute(t)}`, () => {
      throw new HubError('conflict', 409, { reason: 'conditions_changed', open_conditions: open });
    });
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    const confirm = await screen.findByTestId('acts.dialog.confirm');
    const codes = () => screen.getAllByTestId('acts.dialog.conditions.item').map((item) => item.dataset.code);
    const range = () => screen.getByTestId('acts.dialog.conditions.range').textContent;
    const next = () => screen.getByTestId('acts.dialog.conditions.next');
    expect(codes()).toEqual(conditions.slice(0, 10));
    expect(range()).toBe('1–10 of 12');
    expect(confirm).toBeDisabled();
    expect(screen.getByTestId('acts.dialog.conditions.unseen')).toHaveTextContent('Look at every condition first');
    expect(screen.getByTestId('acts.dialog.conditions.back')).toBeDisabled();
    fireEvent.click(next());
    expect(codes()).toEqual(conditions.slice(10));
    expect(range()).toBe('11–12 of 12');
    expect(next()).toBeDisabled();
    expect(confirm).toBeEnabled();
    expect(screen.queryByTestId('acts.dialog.conditions.unseen')).toBeNull();
    // back on the first page everything was seen still
    fireEvent.click(screen.getByTestId('acts.dialog.conditions.back'));
    expect(codes()).toHaveLength(10);
    expect(confirm).toBeEnabled();
    // a longer list starts anew: every page of it is opened before it is confirmed
    fireEvent.click(confirm);
    expect(await screen.findByTestId('acts.dialog.error')).toHaveTextContent('More is open than the list showed');
    expect(range()).toBe('1–10 of 21');
    expect(confirm).toBeDisabled();
    fireEvent.click(next());
    expect(confirm).toBeDisabled();
    fireEvent.click(next());
    expect(codes()).toEqual(open.slice(20));
    expect(confirm).toBeEnabled();
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id, { passed_over: open }) }));
    fireEvent.click(confirm);
    await waitFor(() => expect(screen.queryByTestId('acts.dialog')).toBeNull());
    expect(orders(t).map((body) => (body.passed_over as unknown[]).length)).toEqual([12, 21]);
  });

  it('says every other refusal in words: no executor, a reason of the hub, a code alone', async () => {
    const t = await shown(actsPage());
    const refused = async (words: string) => {
      fireEvent.click(await screen.findByTestId('acts.do.approve'));
      expect(screen.getByTestId('acts.dialog.logged')).toHaveTextContent(/^GitHub writes this in your name\.$/);
      expect(screen.queryByTestId('acts.dialog.method')).toBeNull();
      fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
      expect(await screen.findByTestId('acts.dialog.error')).toHaveTextContent(words);
      fireEvent.click(screen.getByTestId('acts.dialog.cancel'));
    };
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    await refused('central executor is not reachable');
    await withExecutor(t);
    const refuse = (code: string, status: number, reason?: string) =>
      t.client.on(`POST ${actsRoute(t)}`, () => {
        throw new HubError(code, status, reason === undefined ? undefined : { reason });
      });
    refuse('forbidden', 403, 'right_missing');
    await refused('GitHub does not give your account this right');
    refuse('conflict', 409, 'something_new');
    await refused('Another reason (something_new)');
    refuse('rate_limited', 429);
    await refused('Too many attempts');
  });

  it('signs the node ID the page showed', async () => {
    const t = await shown(actsPage());
    const { device } = await withExecutor(t);
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id) }));
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(orders(t)).toHaveLength(1));
    const plain = await openRequest(device.identity.kem, orders(t)[0]!.request as Envelope, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(plain))).toMatchObject({ act: 'merge', node_id: NODE });
  });

  it('offers the methods the repository allows, and the ones a refusal names', async () => {
    const merge = { act: 'merge', refusal: null, conditions: [] };
    const read = outside({ methods: ['merge', 'rebase'], method: 'merge' });
    const t = await shownOutside(actsPage({ acts: [merge], outside: read }));
    await withExecutor(t);
    const options = () =>
      within(screen.getByTestId('acts.dialog.method'))
        .getAllByRole('option')
        .map((option) => (option as HTMLOptionElement).value);
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    expect(screen.getByTestId('acts.dialog.method')).toHaveValue('merge');
    expect(options()).toEqual(['merge', 'rebase']);
    // the repository changed since the page read it
    t.client.on(`POST ${actsRoute(t)}`, () => {
      throw new HubError('conflict', 409, { reason: 'method_not_allowed', allowed_methods: ['rebase'] });
    });
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    const words = `It allows: ${en['method.rebase']}.`;
    expect(await screen.findByTestId('acts.dialog.error')).toHaveTextContent(words);
    expect(options()).toEqual(['rebase']);
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id) }));
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('acts.dialog')).toBeNull());
    expect(orders(t).map((body) => body.method)).toEqual(['merge', 'rebase']);
  });

  it('says before the confirmation what GitHub does not promise', async () => {
    const offer = (act: string, conditions: string[] = []) => ({ act, refusal: null, conditions });
    const acts = [offer('merge', ['draft']), offer('ready'), offer('approve'), offer('close')];
    await shown(actsPage({ draft: true, acts }));
    const said = async (name: string) => {
      fireEvent.click(await screen.findByTestId(`acts.do.${name}`));
      const text = screen.queryByTestId('acts.dialog.limit')?.textContent ?? null;
      fireEvent.click(screen.getByTestId('acts.dialog.cancel'));
      return text;
    };
    expect(await said('merge')).toBe(en['limit.draft']);
    expect(await said('ready')).toBe(en['limit.head']);
    expect(await said('close')).toBe(en['limit.head']);
    expect(await said('approve')).toBeNull();
  });

  it('merges into main and staging with a merge commit by default', async () => {
    await shown(actsPage({ base: 'staging' }));
    fireEvent.click(await screen.findByTestId('acts.do.merge'));
    expect(screen.getByTestId('acts.dialog.method')).toHaveValue('merge');
  });

  it('says what came of the newest acts', async () => {
    const t = await taskWorld();
    const row = (index: number, change: Record<string, unknown>) =>
      actRow(t.me.id, { ...change, id: ACT_ID.replace(/e1$/, `e${index}`) });
    await shown(
      actsPage({
        newest: [
          row(1, { state: 'failed', outcome: 'act_refused' }),
          row(2, { state: 'failed', outcome: 'act_unclear', act: 'rerun', head_sha: null }),
        ],
      }),
    );
    const rows = await screen.findAllByTestId('acts.row');
    expect(rows[0]).toHaveTextContent('Not written');
    expect(rows[0]).toHaveTextContent('GitHub refused it.');
    expect(rows[1]).toHaveTextContent('Unclear');
    expect(rows[1]).toHaveTextContent('Look at the pull request before you try again');
  });

  it('shows the first ten conditions an act passed over, and all of them on their list page', async () => {
    // the hub's order is not that of the words
    const over = Array.from({ length: 12 }, (_, at) => `failed: platform / job-${11 - at}`);
    const page = actsPage({ newest: [actRow(SECOND, { passed_over: over })] });
    const answered: { newest: unknown[] }[] = [];
    const t = await shown(null, {
      before: (world) =>
        world.client.on(`GET ${actsRoute(world)}`, (_body, target) => {
          answered.push(shortActs(page, target));
          return answered.at(-1);
        }),
    });
    fireEvent.click(await screen.findByTestId('acts.row.passed.toggle'));
    expect(screen.getByTestId('acts.row.conditions')).toHaveAttribute('data-count', '12');
    expect(screen.getAllByTestId('acts.row.conditions.item')).toHaveLength(10);
    expect(screen.queryByTestId('acts.row.conditions.next')).toBeNull();
    // the preview reads ten and the exact number, never the whole list
    const targets = () => t.client.of(`GET ${actsRoute(t)}`).map((call) => call.target);
    const whole = `${actsRoute(t)}?repo=DFXswiss%2Fagent&number=2274`;
    expect(new Set(targets())).toEqual(new Set([`${whole}&conditions=10`]));
    for (const { newest } of answered)
      expect(newest).toMatchObject([{ passed_over: over.slice(0, 10), passed_over_total: 12 }]);
    const all = screen.getByTestId('acts.row.conditions.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    const to = `/github/${PULL.repo}/pull/${PULL.number}/all?list=passed&org=${t.org}&act=${ACT_ID}`;
    expect(all).toHaveAttribute('href', to);
    cleanup();
    const routes = [{ path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> }];
    const short = targets().length;
    const { router } = mount(t, routes, to);
    await waitFor(() => expect(screen.getAllByTestId('acts.condition')).toHaveLength(12));
    expect(new Set(targets().slice(short))).toEqual(new Set([whole]));
    // in the hub's order, or by the words; the address keeps the choice
    const codes = () => screen.getAllByTestId('acts.condition').map((row) => row.dataset.code);
    expect(codes()).toEqual(over);
    fireEvent.change(screen.getByTestId('acts.passed.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(codes()).toEqual([...over].sort()));
    expect(new URLSearchParams(router.state.location.search).get('sort')).toBe('name');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'job-11' } });
    await waitFor(() => expect(codes()).toEqual(['failed: platform / job-11']));
    cleanup();
    mount(t, routes, `${to}&sort=name`);
    await waitFor(() => expect(codes()).toEqual([...over].sort()));
    cleanup();
    // an act that is no longer among the newest, and an address that names none, which reads nothing
    mount(t, routes, to.replace(ACT_ID, SECOND));
    await waitFor(() =>
      expect(screen.getByTestId('acts.passed.all.empty')).toHaveTextContent('no longer among the newest ten'),
    );
    cleanup();
    const before = reads(t);
    mount(t, routes, to.replace(ACT_ID, 'none'));
    expect(await screen.findByTestId('acts.passed.all.empty')).toHaveAttribute('data-status', 'ready');
    expect(reads(t)).toBe(before);
  });

  it('says that the conditions of an act could not be read, and reads them again', async () => {
    let fails = true;
    const t = await taskWorld();
    t.client.on(`GET ${actsRoute(t)}`, () => {
      if (fails) throw new HubError('unavailable', 503);
      return actsPage({ newest: [actRow(t.me.id, { passed_over: ['draft'] })] });
    });
    const at = `/github/${PULL.repo}/pull/${PULL.number}/all?list=passed&org=${t.org}&act=${ACT_ID}`;
    mount(t, [{ path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> }], at);
    expect(await screen.findByTestId('acts.passed.all.failed')).toHaveAttribute('data-code', 'unavailable');
    fails = false;
    fireEvent.click(screen.getByTestId('acts.passed.all.retry'));
    expect(await screen.findByTestId('acts.condition')).toHaveAttribute('data-code', 'draft');
  });

  it('speaks German', async () => {
    await shown(actsPage(), { locale: 'de' });
    expect(await screen.findByTestId('acts.do.merge')).toHaveTextContent(
      de.despite.replace('{act}', de['do.merge']).replace('{count}', '2'),
    );
  });
});

describe('the runs of the branch', () => {
  const open = async () => {
    fireEvent.click(await screen.findByTestId('acts.branch.toggle'));
  };

  it('are read when a person opens them; a finished one runs again, a workflow starts', async () => {
    const t = await shown(actsPage());
    await withExecutor(t);
    const runs = [
      run(),
      run({ id: 78, workflow: null, status: 'in_progress', conclusion: null }),
      run({ id: 79, workflow: null, conclusion: 'stale' }),
    ];
    t.client.on(runsRoute(t), () => ({ runs, workflows: [{ workflow: 'ci.yml' }] }));
    await screen.findByTestId('acts.offered');
    expect(t.client.of(runsRoute(t))).toHaveLength(0);
    await open();
    const rows = await screen.findAllByTestId('acts.run');
    expect(rows.map((row) => row.dataset.run)).toEqual(['77', '78', '79']);
    expect(rows[0]).toHaveTextContent('Failed');
    expect(rows[1]).toHaveTextContent('Running');
    expect(rows[1]).toHaveTextContent('78');
    expect(rows[2]).toHaveTextContent('Unknown state');
    expect(within(rows[0]!).getByRole('link')).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/agent/actions/runs/77',
    );
    expect(within(rows[1]!).queryByTestId('acts.run.again')).toBeNull();
    t.client.on(`POST ${actsRoute(t)}`, (body) => ({
      act: actRow(t.me.id, { act: (body as { act: string }).act, head_sha: null }),
    }));
    fireEvent.click(within(rows[0]!).getByTestId('acts.run.again'));
    expect(screen.getByTestId('acts.dialog.target')).toHaveTextContent('dfxswiss/agent: ci.yml #77');
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('acts.dialog')).toBeNull());
    expect(orders(t)[0]).toMatchObject({ act: 'rerun', repo: 'dfxswiss/agent', run_id: 77, passed_over: [] });
    // the failed jobs alone, for a run with one
    expect(within(screen.getAllByTestId('acts.run')[2]!).queryByTestId('acts.run.failed')).toBeNull();
    fireEvent.click(within(screen.getAllByTestId('acts.run')[0]!).getByTestId('acts.run.failed'));
    expect(screen.getByTestId('acts.dialog.confirm')).toHaveTextContent('Run failed jobs again');
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('acts.dialog')).toBeNull());
    expect(orders(t)[1]).toMatchObject({ act: 'rerun', run_id: 77, failed_only: true });
    // a run whose workflow the hub does not know is named by its number
    fireEvent.click(within(screen.getAllByTestId('acts.run')[2]!).getByTestId('acts.run.again'));
    expect(screen.getByTestId('acts.dialog.target')).toHaveTextContent('dfxswiss/agent: #79');
    fireEvent.click(screen.getByTestId('acts.dialog.cancel'));
    const start = screen.getByTestId('acts.dispatch');
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByTestId('acts.workflow'), { target: { value: ' ci.yml ' } });
    fireEvent.click(start);
    expect(screen.getByTestId('acts.dialog.target')).toHaveTextContent('dfxswiss/agent: ci.yml @ feature');
    fireEvent.click(screen.getByTestId('acts.dialog.confirm'));
    await waitFor(() => expect(orders(t)).toHaveLength(3));
    expect(orders(t)[2]).toMatchObject({ act: 'dispatch', workflow: 'ci.yml', branch: 'feature' });
  });

  it('say that none is known, and a failed read with its way back', async () => {
    const t = await shown(actsPage());
    t.client.on(runsRoute(t), () => {
      throw new HubError('unavailable', 503);
    });
    await open();
    expect(await screen.findByTestId('acts.runs.failed')).toHaveTextContent('could not be read');
    t.client.on(runsRoute(t), () => ({ runs: [], workflows: [] }));
    fireEvent.click(screen.getByTestId('acts.runs.retry'));
    expect(await screen.findByTestId('acts.runs.none')).toBeVisible();
  });
});
