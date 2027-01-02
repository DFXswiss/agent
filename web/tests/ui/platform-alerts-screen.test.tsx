// U-WEB-platform-alerts (06-web.md section 7.6a, ADR-4754): the list page of the platform's alert rules. The states in
// words with their tone, never green without a current evaluation; the device by its name, never by its ID; search,
// filter and orders; a new read on a frame with a change and after a reconnect only, and on no timer; its loading,
// failed and empty states; and the neutral "not available" page, without a request, for anybody else.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { navEntries } from '../../src/ui/nav';
import { PlatformAlertsScreen } from '../../src/ui/screens/platform-alerts/PlatformAlertsScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const GET = 'GET /v1/platform/alerts';
const NOW = Date.parse('2026-12-31T10:00:30.000Z');
const DEVICE = '01930014-0000-7000-8000-000000000014';
const at = [{ path: '/platform/alerts', element: <PlatformAlertsScreen /> }];
const TIMES = { evaluated_at: '2026-12-31T10:00:00.000Z', stale_at: '2026-12-31T10:02:30.000Z' };

const row = (rule: string, state: string, over: Record<string, unknown> = {}) => ({
  rule,
  title: `Title of ${rule}`,
  severity: 'warning',
  component: 'agent-platform',
  operator: 'gt',
  threshold: 0,
  for_seconds: 0,
  labels: {},
  device_name: null,
  state,
  since: '2026-12-31T09:00:00.000Z',
  value: null,
  reason: null,
  ...TIMES,
  ...over,
});
const FIRING = row('agent-runner-hub-disconnected', 'firing', {
  severity: 'critical',
  labels: { device: DEVICE },
  device_name: 'device-a',
});
const ROWS = [
  FIRING,
  row('agent-hub-github-hook-unhealthy', 'firing', {
    labels: { hook: 'app:1', reason: 'failing', statement: 'abc', scope: 'platform', other: 'plain' },
    since: '2026-12-31T09:59:00.000Z',
  }),
  row('agent-hub-data-volume-warning', 'pending'),
  row('agent-runner-session-oom', 'no_data', { reason: 'device_only' }),
  row('agent-hub-of-a-newer-hub', 'ok'),
];

async function world(admin = true): Promise<TaskWorld> {
  const t = await taskWorld();
  const current = t.store.getState().orgs.platform!;
  const roles = admin ? new Map([[pairKey(t.me.id, 'inviter'), 1]]) : new Map<string, number>();
  setPlatform(t.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
  return t;
}

const open = (t: TaskWorld, query = '', locale: 'en' | 'de' = 'en') => mount(t, at, `/platform/alerts${query}`, locale);
const rows = () => screen.queryAllByTestId('platform-alerts.row');
const rules = () => rows().map((item) => item.dataset.rule);
const states = () =>
  screen.queryAllByTestId('platform-alerts.state').map((item) => [item.textContent, item.dataset.tone]);
const told = (t: TaskWorld, changed: boolean, minute = 1) =>
  act(() => {
    applyFrame(
      t.store,
      'platform_alerts',
      {
        evaluated_at: `2026-12-31T10:0${minute}:00.000Z`,
        stale_at: `2026-12-31T10:0${minute + 2}:30.000Z`,
        changed,
      },
      NOW,
    );
  });

beforeEach(() => vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true }));
afterEach(() => vi.useRealTimers());

describe('the page of the alert rules', () => {
  it("shows the rules in the hub's order, each with its state in words and tone", async () => {
    const t = await world();
    t.client.on(GET, () => ({ alerts: ROWS }));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(5));
    expect(rules()).toEqual(ROWS.map(({ rule }) => rule));
    expect(states()).toEqual([
      ['Firing, critical', 'bad'],
      ['Firing, warning', 'warn'],
      ['Pending', 'warn'],
      ['No data', 'neutral'],
      ['In order', 'good'],
    ]);
    const [firing, hook, , noData, newer] = rows();
    expect(within(firing!).getByTestId('platform-alerts.name')).toHaveTextContent(
      'Agent runner disconnected from the hub',
    );
    // a device by its name, never by its ID
    expect(within(firing!).getByTestId('platform-alerts.about')).toHaveTextContent(/^device-a$/);
    expect(document.body.textContent).not.toContain(DEVICE);
    // how long ago the state began, and the exact time on demand
    const since = within(firing!).getByTestId('platform-alerts.since');
    expect(since).toHaveTextContent(/^Changed 1 h ago$/);
    fireEvent.click(within(since).getByTestId('platform-alerts.since.time.toggle'));
    expect(within(since).getByTestId('platform-alerts.since.time.exact')).toHaveTextContent(/\d\d:\d\d/);
    expect(within(hook!).getByTestId('platform-alerts.about')).toHaveTextContent(
      /^Webhook: app:1 · Reason: failing · plain$/,
    );
    expect(within(noData!).getByTestId('platform-alerts.reason')).toHaveTextContent('Only the device itself measures');
    // a rule these texts do not know has the hub's title
    expect(within(newer!).getByTestId('platform-alerts.name')).toHaveTextContent('Title of agent-hub-of-a-newer-hub');
    expect(screen.getByTestId('platform-alerts.evaluated')).toHaveTextContent(/^Checked /);
  });

  it('is there in German, with a device without a readable name', async () => {
    const t = await world();
    t.client.on(GET, () => ({ alerts: [{ ...FIRING, device_name: null }] }));
    open(t, '', 'de');
    await waitFor(() => expect(states()).toEqual([['Alarm, kritisch', 'bad']]));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Alarme der Plattform');
    expect(screen.getByTestId('platform-alerts.name')).toHaveTextContent('Agent-Runner nicht mit dem Hub verbunden');
    expect(screen.getByTestId('platform-alerts.about')).toHaveTextContent('Gerät ohne lesbaren Namen');
  });

  it('hands out the ID of a VM by its copy control alone, and finds the row of a pasted one', async () => {
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    const t = await world();
    const short = row('agent-runner-vm-memory', 'firing', {
      labels: { device: DEVICE, vm: 'vm-0a1b2c3d', kind: 'agent' },
      device_name: 'device-a',
    });
    t.client.on(GET, () => ({ alerts: [short, ...ROWS] }));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(6));
    const [first] = rows();
    expect(within(first!).getByTestId('platform-alerts.about')).toHaveTextContent(/^device-a · Kind: agent$/);
    expect(within(first!).getByTestId('platform-alerts.vm.text')).toHaveTextContent(/^VM$/);
    expect(document.body.textContent).not.toContain('vm-0a1b2c3d');
    expect(document.querySelector('[title*="vm-0a1b2c3d"], [aria-label*="vm-0a1b2c3d"]')).toBeNull();
    expect(screen.getAllByTestId('calm.copy-id')).toHaveLength(1);
    fireEvent.click(within(first!).getByTestId('calm.copy-id'));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('vm-0a1b2c3d'));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search alerts' }), { target: { value: 'vm-0a1b2c3d' } });
    await waitFor(() => expect(rules()).toEqual(['agent-runner-vm-memory']));
  });

  it('finds a rule by its words, filters by state and orders by the newest change and by name', async () => {
    const t = await world();
    t.client.on(GET, () => ({ alerts: ROWS }));
    const { router } = open(t);
    await waitFor(() => expect(rows()).toHaveLength(5));
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search alerts' }), { target: { value: 'device-a' } });
    await waitFor(() => expect(rules()).toEqual([FIRING.rule]));
    await act(() => router.navigate('/platform/alerts?state=no_data'));
    await waitFor(() => expect(rules()).toEqual(['agent-runner-session-oom']));
    await act(() => router.navigate('/platform/alerts?sort=since'));
    await waitFor(() => expect(rules()[0]).toBe('agent-hub-github-hook-unhealthy'));
    await act(() => router.navigate('/platform/alerts?sort=name'));
    await waitFor(() => expect(rules().at(-1)).toBe('agent-hub-of-a-newer-hub'));
    expect(t.client.of(GET)).toHaveLength(1);
  });

  it('turns every state grey at the end the hub named, and none stays green', async () => {
    const t = await world();
    t.client.on(GET, () => ({ alerts: ROWS }));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(5));
    await act(() => vi.advanceTimersByTimeAsync(115_000));
    expect(states().at(-1)).toEqual(['In order', 'good']);
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(states().map(([, tone]) => tone)).toEqual(Array(5).fill('neutral'));
    expect(states()[0]![0]).toBe('Not known (last: Firing, critical)');
    expect(screen.getByTestId('platform-alerts.evaluated')).toHaveTextContent(/^The hub last checked the rules on /);
    // no timer reads the list again
    expect(t.client.of(GET)).toHaveLength(1);
    // the hub evaluates again: the same states count once more, without a read
    told(t, false, 2);
    expect(states().at(-1)).toEqual(['In order', 'good']);
    expect(t.client.of(GET)).toHaveLength(1);
  });

  it('shows the fresh state of a device beside rules that were not evaluated yet, and ends each by its own', async () => {
    const t = await world();
    // the first event of an empty hub: the other rules are stored without data and ended a millisecond later
    const evaluated = '2026-12-31T10:00:29.000Z';
    const fresh = { evaluated_at: evaluated, stale_at: '2026-12-31T10:02:59.000Z' };
    const ended = { evaluated_at: evaluated, stale_at: '2026-12-31T10:00:29.001Z' };
    t.client.on(GET, () => ({
      alerts: [
        { ...FIRING, state: 'pending', ...fresh },
        row('agent-hub-data-volume-warning', 'no_data', { reason: 'figures_old', ...ended }),
      ],
    }));
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(states()).toEqual([
      ['Pending', 'warn'],
      ['Not known (last: No data)', 'neutral'],
    ]);
    // the evaluation as a whole stays unknown
    expect(screen.getByTestId('platform-alerts.evaluated')).toHaveAttribute('data-stale', 'true');
    await act(() => vi.advanceTimersByTimeAsync(150_000));
    expect(states()[0]).toEqual(['Not known (last: Pending)', 'neutral']);
    expect(t.client.of(GET)).toHaveLength(1);
  });

  it('reads the list again on a change and after a reconnect, and never counts an old list as new', async () => {
    const t = await world();
    let release: () => void = () => undefined;
    let held: Promise<void> | null = null;
    let alerts = ROWS;
    t.client.on(GET, async () => {
      await held;
      return { alerts };
    });
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(5));
    held = new Promise<void>((done) => (release = done));
    alerts = [
      { ...FIRING, state: 'ok', evaluated_at: '2026-12-31T10:01:00.000Z', stale_at: '2026-12-31T10:03:30.000Z' },
    ];
    told(t, true);
    expect(t.client.of(GET)).toHaveLength(2);
    // the new list is not there yet: what is shown ends when its own evaluation does
    await act(() => vi.advanceTimersByTimeAsync(125_000));
    expect(states()[0]).toEqual(['Not known (last: Firing, critical)', 'neutral']);
    await act(async () => release());
    await waitFor(() => expect(states()).toEqual([['In order', 'good']]));
    act(() => void applyFrame(t.store, 'hello', {}, NOW));
    await waitFor(() => expect(t.client.of(GET)).toHaveLength(3));
  });

  it('says that it loads, that the read failed with "Reload", and that the hub evaluated nothing yet', async () => {
    const t = await world();
    let fail = true;
    t.client.on(GET, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { alerts: [] };
    });
    open(t);
    expect(screen.getByTestId('platform-alerts.loading')).toHaveTextContent('Loading the alerts…');
    expect(await screen.findByTestId('platform-alerts.failed')).toHaveTextContent(
      /^The alerts could not be loaded: \S/,
    );
    fail = false;
    fireEvent.click(screen.getByTestId('platform-alerts.reload'));
    expect(await screen.findByTestId('platform-alerts.empty')).toHaveTextContent(
      'The hub has not checked the alert rules yet.',
    );
    expect(screen.queryByTestId('platform-alerts.evaluated')).toBeNull();
  });

  it.each(['answer', 'failure'])('takes no late %s of a read a newer one replaced', async (late) => {
    const t = await world();
    let settle: (() => void) | null = null;
    t.client.on(GET, () => {
      if (settle !== null) return { alerts: [FIRING] };
      return new Promise((resolve, reject) => {
        settle = () => (late === 'answer' ? resolve({ alerts: ROWS }) : reject(new HubError('unavailable', 503)));
      });
    });
    open(t);
    await waitFor(() => expect(settle).not.toBeNull());
    told(t, true);
    await waitFor(() => expect(rows()).toHaveLength(1));
    await act(async () => settle!());
    expect(rows()).toHaveLength(1);
    expect(screen.queryByTestId('platform-alerts.failed')).toBeNull();
  });

  it('shows nothing of an earlier read once the hub refuses', async () => {
    const t = await world();
    let refuse = false;
    t.client.on(GET, () => {
      if (refuse) throw new HubError('forbidden', 403);
      return { alerts: ROWS };
    });
    open(t);
    await waitFor(() => expect(rows()).toHaveLength(5));
    refuse = true;
    told(t, true);
    expect(await screen.findByTestId('platform-alerts.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(rows()).toHaveLength(0);
  });

  it('is not available to anybody but a platform admin, asks for nothing and has no entry in the navigation', async () => {
    const t = await world(false);
    t.client.on(GET, () => ({ alerts: ROWS }));
    open(t);
    expect(await screen.findByTestId('platform-alerts.forbidden')).toBeInTheDocument();
    expect(t.client.of(GET)).toHaveLength(0);
    const entry = navEntries().find(({ id }) => id === 'platform-alerts')!;
    expect(entry.hidden!(t.store.getState())).toBe(true);
    expect(entry.hidden!((await world()).store.getState())).toBe(false);
  });
});
