// Every GitHub identity of the platform with its free share on the sub-page `/o/:org/github-quota`
// (`GitHubQuotaScreen.tsx`, 06-web.md section 4.0): the full list behind the ten rows of the section "GitHub quota", the
// scarcest first or by name as the hub orders them (E-101), found by its name, for the period of the address; that the
// hub's order is not the current one; its loading, failed and empty states; and the neutral "not available" page,
// without a request, for a reader who is no platform admin.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { GitHubQuotaScreen } from '../../src/ui/screens/home/GitHubQuotaScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const GET = 'GET /v1/platform/github-quota/identities';
const TARGET = '/v1/platform/github-quota/identities';
const NOW = Date.parse('2026-12-28T10:00:00.000Z');
const RESET = '2026-12-28T10:20:00.000Z';
const at = [{ path: '/o/:org/github-quota', element: <GitHubQuotaScreen /> }];

const row = (login: string, percent: number | null) => ({
  identity: `account:${login.length}${login.charCodeAt(0)}`,
  kind: 'account',
  app: null,
  account: login,
  now: percent === null ? null : { limit: 1000, remaining: percent * 10, percent, reset_at: RESET },
});
const CURRENT = {
  state: 'current',
  as_of: '2026-12-28T09:59:55.000Z',
  valid_until: '2026-12-28T10:00:55.000Z',
  then: 'behind',
  read_at: '2026-12-28T10:00:00.000Z',
};
const answer = (identities: readonly unknown[], kept: unknown = CURRENT) => ({ kept, identities, next_after: null });
/** The orders of the hub, neither of which a sort in the browser would give: by name it puts "Bravo" last here. */
const SCARCEST = [row('Charlie', 2.5), row('Alpha', 80), row('Bravo', null)];
const BY_NAME = [row('Charlie', 2.5), row('Bravo', null), row('Alpha', 80)];
const ordered = (_body: unknown, target: string) =>
  answer(new URL(target, 'https://hub.test').searchParams.get('sort') === 'name' ? BY_NAME : SCARCEST);

async function world(admin = true): Promise<TaskWorld> {
  const t = await taskWorld();
  const current = t.store.getState().orgs.platform!;
  const roles = admin ? new Map([[pairKey(t.me.id, 'inviter'), 1]]) : new Map<string, number>();
  setPlatform(t.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
  return t;
}

const open = (t: TaskWorld, query = '', locale: 'en' | 'de' = 'en') =>
  mount(t, at, `/o/${t.org}/github-quota${query}`, locale);
const names = () => screen.queryAllByTestId('subscriptions.github.row.name').map((name) => name.textContent);

beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe('the sub-page of every GitHub identity', () => {
  it("lists them with their free share and the time to their reset in the hub's order, in German", async () => {
    const t = await world();
    t.client.on(GET, ordered);
    open(t, '?range=7d', 'de');
    await waitFor(() => expect(names()).toEqual(['Konto Charlie', 'Konto Alpha', 'Konto Bravo']));
    expect(t.client.of(GET).map((call) => call.target)).toEqual([`${TARGET}?range=7d&sort=scarcest`]);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Alle GitHub-Zugänge');
    expect(screen.getByTestId('home.github-quota.page.back')).toHaveAttribute('href', `/o/${t.org}`);
    const rows = screen.getByTestId('home.github-quota.page.rows');
    expect(within(rows).getAllByTestId('subscriptions.github.row.free')[0]).toHaveTextContent(/^2,5\s%\sfrei$/);
    const reset = within(rows).getAllByTestId('subscriptions.github.row.reset')[0]!;
    expect(reset).toHaveTextContent(/^wieder voll in 20\sMin\.$/);
    // the exact time on demand, by keyboard and touch (C7)
    fireEvent.click(within(reset).getByRole('button'));
    expect(within(reset).getByTestId('subscriptions.github.row.reset.time.exact')).toHaveTextContent(/\d\d:\d\d/);
    expect(screen.queryByTestId('subscriptions.github.outdated')).toBeNull();
    expect(within(rows).getAllByTestId('subscriptions.github.row.none')).toHaveLength(1);
  });

  it('asks the hub for the order by name and finds one by its name; an unknown period is the last 24 hours', async () => {
    const t = await world();
    t.client.on(GET, ordered);
    const { router } = open(t, '?range=x');
    await waitFor(() => expect(names()).toHaveLength(3));
    expect(t.client.of(GET)[0]!.target).toBe(`${TARGET}?range=24h&sort=scarcest`);
    await act(() => router.navigate(`/o/${t.org}/github-quota?range=x&sort=name`));
    await waitFor(() => expect(names()).toEqual(['Account Charlie', 'Account Bravo', 'Account Alpha']));
    expect(t.client.of(GET).at(-1)!.target).toBe(`${TARGET}?range=24h&sort=name`);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search GitHub accesses' }), { target: { value: 'brav' } });
    await waitFor(() => expect(names()).toEqual(['Account Bravo']));
  });

  it('keeps the list while it reads the other order', async () => {
    const t = await world();
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    t.client.on(GET, async (body, target) => {
      if (target.endsWith('sort=name')) await held;
      return ordered(body, target);
    });
    const { router } = open(t);
    await waitFor(() => expect(names()).toHaveLength(3));
    await act(() => router.navigate(`/o/${t.org}/github-quota?sort=name`));
    expect(names()).toEqual(['Account Charlie', 'Account Alpha', 'Account Bravo']);
    expect(screen.queryByTestId('home.github-quota.loading')).toBeNull();
    await act(async () => release());
    await waitFor(() => expect(names()).toEqual(['Account Charlie', 'Account Bravo', 'Account Alpha']));
  });

  it("says above the list that the hub's order is not the current one, in German", async () => {
    const t = await world();
    const kept = { ...CURRENT, state: 'behind', as_of: '2026-12-28T09:55:00.000Z', valid_until: null, then: null };
    t.client.on(GET, () => answer(SCARCEST, kept));
    open(t, '', 'de');
    expect(await screen.findByTestId('subscriptions.github.outdated')).toHaveTextContent(
      /^Der freie Anteil ist nicht aktuell \(zuletzt berechnet vor 5\sMin\.\)\.$/,
    );
    expect(names()).toHaveLength(3);
  });

  it('says that it loads, that the read failed with "Reload", and that a period has none', async () => {
    const t = await world();
    let fail = true;
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    t.client.on(GET, async () => {
      await held;
      if (fail) throw new HubError('unavailable', 503);
      return answer([]);
    });
    open(t);
    expect(await screen.findByTestId('home.github-quota.loading')).toHaveTextContent('Loading the GitHub quota…');
    await act(async () => release());
    expect(await screen.findByTestId('home.github-quota.failed')).toHaveTextContent(
      /^The GitHub quota could not be loaded: \S/,
    );
    fail = false;
    fireEvent.click(screen.getByTestId('home.github-quota.reload'));
    expect(await screen.findByTestId('home.github-quota.empty')).toHaveTextContent('No GitHub access in this period.');
    expect(screen.queryByTestId('home.github-quota.failed')).toBeNull();
  });

  it('is not available to anybody but a platform admin, and asks for nothing', async () => {
    const t = await world(false);
    t.client.on(GET, ordered);
    open(t);
    expect(await screen.findByTestId('home.github-quota.forbidden')).toBeInTheDocument();
    expect(names()).toEqual([]);
    expect(t.client.of(GET)).toHaveLength(0);
  });
});
