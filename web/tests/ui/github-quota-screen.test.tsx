// Every GitHub identity of the platform with its free share on the sub-page `/o/:org/github-quota`
// (`GitHubQuotaScreen.tsx`, 06-web.md section 4.0): the full list behind the ten rows of the section "GitHub quota", the
// scarcest first or by name, found by its name, for the period of the address; its loading, failed and empty states; and
// the neutral "not available" page, without a request, for a reader who is no platform admin.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { GitHubQuotaScreen } from '../../src/ui/screens/home/GitHubQuotaScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const GET = 'GET /v1/platform/github-quota';
const NOW = Date.parse('2026-12-28T10:00:00.000Z');
const RESET = '2026-12-28T10:20:00.000Z';
const at = [{ path: '/o/:org/github-quota', element: <GitHubQuotaScreen /> }];

const line = (login: string, percent: number | null) => ({
  identity: `account:${login.length}${login.charCodeAt(0)}`,
  kind: 'account',
  app: null,
  account: login,
  now: percent === null ? null : { limit: 1000, remaining: percent * 10, percent, reset_at: RESET },
  held: 0,
  values: [percent],
});
const answer = (lines: readonly unknown[]) => ({
  to: '2026-12-28T10:05:00.000Z',
  times: [NOW / 1000],
  lines,
  scarcest: null,
  free: null,
  held: 0,
  next_after: null,
});
const LINES = [line('Alpha', 80), line('Bravo', null), line('Charlie', 2.5)];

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
  it('lists them with their free share and reset, the scarcest first and those without a word last, in German', async () => {
    const t = await world();
    t.client.on(GET, () => answer(LINES));
    open(t, '?range=7d', 'de');
    await waitFor(() => expect(names()).toEqual(['Konto Charlie', 'Konto Alpha', 'Konto Bravo']));
    expect(t.client.of(GET).map((call) => call.target)).toEqual(['/v1/platform/github-quota?range=7d']);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Alle GitHub-Zugänge');
    expect(screen.getByTestId('home.github-quota.page.back')).toHaveAttribute('href', `/o/${t.org}`);
    const rows = screen.getByTestId('home.github-quota.page.rows');
    expect(within(rows).getAllByTestId('subscriptions.github.row.free')[0]).toHaveTextContent(/^2,5\s%\sfrei$/);
    expect(within(rows).getAllByTestId('subscriptions.github.row.reset')[0]).toHaveTextContent(
      /^wieder voll um \d\d:\d\d$/,
    );
    expect(within(rows).getAllByTestId('subscriptions.github.row.none')).toHaveLength(1);
  });

  it('orders by name and finds one by its name; an unknown period is the last 24 hours', async () => {
    const t = await world();
    t.client.on(GET, () => answer(LINES));
    const { router } = open(t, '?range=x');
    await waitFor(() => expect(names()).toHaveLength(3));
    expect(t.client.of(GET)[0]!.target).toBe('/v1/platform/github-quota?range=24h');
    await act(() => router.navigate(`/o/${t.org}/github-quota?range=x&sort=name`));
    await waitFor(() => expect(names()).toEqual(['Account Alpha', 'Account Bravo', 'Account Charlie']));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search GitHub accesses' }), { target: { value: 'brav' } });
    await waitFor(() => expect(names()).toEqual(['Account Bravo']));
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
    t.client.on(GET, () => answer(LINES));
    open(t);
    expect(await screen.findByTestId('home.github-quota.forbidden')).toBeInTheDocument();
    expect(names()).toEqual([]);
    expect(t.client.of(GET)).toHaveLength(0);
  });
});
