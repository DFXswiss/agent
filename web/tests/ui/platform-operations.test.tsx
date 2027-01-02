// U-WEB-ui-platform-operations (screens, ADR-4753): the operations page and its list page only for platform admins, every
// colour with its word and every state in words, the hub's numbers per colour, the empty state, old data grey and never
// green while the page stays open, a new read on the live frame and on a reconnect and none by a timer, and failures
// beside what the page still shows.
import { act, cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { exactTime } from '../../src/core/calm/time';
import { formatTime } from '../../src/core/encoding/time';
import { localTimeZone } from '../../src/core/i18n';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { isCurrent } from '../../src/ui/nav';
import { nav } from '../../src/ui/screens/platform-operations/nav';
import { PlatformOperationsAllScreen } from '../../src/ui/screens/platform-operations/PlatformOperationsAllScreen';
import { PlatformOperationsScreen } from '../../src/ui/screens/platform-operations/PlatformOperationsScreen';
import { routes } from '../../src/ui/screens/platform-operations/routes';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { mount } from './org-world';

const PAGE = '/platform/operations';
const ALL = '/platform/operations/all';
const ROUTE = 'GET /v1/platform/operations';
const NOW = Date.parse('2026-12-31T10:00:00.000Z');
const at = [
  { path: PAGE, element: <PlatformOperationsScreen /> },
  { path: ALL, element: <PlatformOperationsAllScreen /> },
];

/** A world whose user holds the platform role `operator` (or none), then the page's clock. */
async function world(granted = true): Promise<OrgWorld> {
  const w = await orgWorld();
  const current = w.store.getState().orgs.platform!;
  const roles = granted ? new Map([[pairKey(w.me.id, 'operator'), 1]]) : new Map<string, number>();
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
  vi.useFakeTimers({ now: NOW });
  return w;
}

type Fields = Record<string, unknown>;

/** An item measured now, valid for a minute. */
const item = (key: string, colour: string, fields: Fields = {}): Fields => ({
  key,
  kind: 'device',
  ref: key,
  name: `device-${key}`,
  state: 'online',
  colour,
  value: {},
  measured_at: formatTime(Date.now()),
  stale_at: formatTime(Date.now() + 60_000),
  changed_at: formatTime(Date.now()),
  ...fields,
});

const answer = (items: readonly Fields[], fields: Fields = {}): Fields => {
  const count = (colour: string) => items.filter((one) => one.colour === colour).length;
  return {
    as_of: formatTime(Date.now()),
    summary: {
      total: items.length,
      ...Object.fromEntries(['red', 'yellow', 'green', 'grey'].map((colour) => [colour, count(colour)])),
      measured_at: formatTime(Date.now()),
      stale_at: formatTime(Date.now() + 60_000),
    },
    items,
    truncated: false,
    ...fields,
  };
};

const pass = (ms = 0) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const reads = (w: OrgWorld) => w.client.of(ROUTE).map((call) => call.target);
const rows = () => screen.queryAllByTestId('platform-operations.item');
const colours = () => rows().map((row) => row.dataset.colour);
const figure = (colour: string) => screen.getByTestId(`platform-operations.overview.figure.${colour}`);
const text = (row: HTMLElement, part: string) =>
  within(row).queryByTestId(`platform-operations.item.${part}`)?.textContent ?? null;

async function open(w: OrgWorld, path = PAGE, locale: 'en' | 'de' = 'en') {
  const mounted = mount(w, at, path, {}, locale);
  await pass();
  return mounted;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('the operations page', () => {
  it('is registered with both of its addresses, in the navigation of platform admins alone', async () => {
    expect(routes.map((route) => route.path)).toEqual([PAGE, ALL]);
    const admin = await world();
    expect(nav).toHaveLength(1);
    // the operations sources below the page's address have an entry of their own (ADR-4755)
    const current = [PAGE, ALL, '/platform/operations/sources'].filter((path) => isCurrent(nav[0]!, path));
    expect(current).toEqual([PAGE, ALL]);
    expect(nav[0]!.hidden!(admin.store.getState())).toBe(false);
    vi.useRealTimers();
    const nobody = await world(false);
    expect(nav[0]!.hidden!(nobody.store.getState())).toBe(true);
  });

  it.each([PAGE, ALL])('shows nothing of an item without the right and asks for nothing: %s', async (path) => {
    const w = await world(false);
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    await open(w, path);
    expect(screen.getByTestId('platform-operations.forbidden')).toBeVisible();
    await pass(300_000);
    expect(reads(w)).toEqual([]);
    expect(document.body.textContent).not.toContain('device-');
  });

  it('drops what it showed when the hub takes the right away', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    await open(w);
    expect(document.body.textContent).toContain('device-a');
    w.client.on(ROUTE, () => {
      throw new HubError('forbidden', 403);
    });
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    expect(screen.getByTestId('platform-operations.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(document.body.textContent).not.toContain('device-');
  });

  it.each([PAGE, ALL])('says that nothing is there while the hub holds no item: %s', async (path) => {
    const w = await world();
    w.client.on(ROUTE, () => answer([], { summary: null }));
    mount(w, at, path);
    expect(screen.getByTestId('platform-operations.loading')).toBeVisible();
    await pass();
    expect(screen.getByTestId('platform-operations.empty')).toHaveTextContent('Nothing is in operation yet.');
    expect(rows()).toHaveLength(0);
    await pass(300_000);
    expect(reads(w)).toHaveLength(1); // nothing ends, so nothing is asked again: the frame tells
  });

  it('shows every colour with its word, the state in words and the hub’s numbers', async () => {
    const w = await world();
    const items = [
      item('a', 'red', { state: 'offline', value: { last_seen_at: formatTime(NOW - 3_600_000), reasons: [] } }),
      item('b', 'yellow', { state: 'restricted', name: 'device-a', value: { number: 2 } }),
      item('c', 'grey', { state: 'unknown', name: null, measured_at: null, stale_at: null }),
      item('d', 'green'),
    ];
    w.client.on(ROUTE, () => answer(items));
    await open(w);
    expect(reads(w)).toEqual(['/v1/platform/operations?order=state&limit=10']);
    expect(rows().map((row) => [row.dataset.colour, text(row, 'colour'), text(row, 'state')])).toEqual([
      ['red', 'Bad', 'Offline'],
      ['yellow', 'Limited', 'Restricted'],
      ['grey', 'No current data', 'Not known'],
      ['green', 'Good', 'Online'],
    ]);
    const tones = rows().map((row) => within(row).getByTestId('platform-operations.item.colour').dataset.tone);
    expect(tones).toEqual(['bad', 'warn', 'neutral', 'good']);
    for (const colour of ['red', 'yellow', 'green', 'grey']) expect(figure(colour)).toHaveTextContent(/1$/);
    const links = rows().map((row) => within(row).getByTestId('platform-operations.item.link'));
    expect(links.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['device-a', '/platform/fleet/a'],
      ['device-a · no. 2', '/platform/fleet/b'],
      ['Device without a readable name', '/platform/fleet/c'],
      ['device-d', '/platform/fleet/d'],
    ]);
    expect(rows()[0]!.textContent).toContain('last seen');
    expect(text(rows()[0]!, 'last')).toBe('1 h ago');
    expect(text(rows()[0]!, 'kind')).toBe('Device');
    expect(text(rows()[2]!, 'age')).toBe('never');
    expect(text(rows()[3]!, 'age')).not.toBe('never');
    expect(screen.queryByTestId('platform-operations.overview.show-all')).toBeNull();
    fireEvent.click(screen.getByTestId('platform-operations.info'));
    expect(document.body.textContent).toContain('Old data is never green.');
  });

  it('names each kind of the hub’s own environment and puts its figures into words', async () => {
    const w = await world();
    const own = (kind: string, state: string, value: Fields) =>
      item(kind, 'green', { kind, ref: null, name: null, state, value });
    w.client.on(ROUTE, () =>
      answer([
        own('hub', 'ok', { version: '1.2.3', commit: 'c0ffee' }),
        own('volume', 'warning', { used_percent: 85 }),
        own('backup', 'stale', { last_success_at: formatTime(NOW - 86_400_000) }),
        own('subscriptions', 'waiting', { waiting: 2 }),
        own('log_access', 'failed', { waiting: 0, last_seen_at: 'odd' }),
        item('x', 'green', { kind: 'probe', name: 'env-a', state: 'odd' }),
        item('y', 'green', { ref: null }),
      ]),
    );
    await open(w);
    // only a device the hub names by its id leads to a page
    expect(screen.queryAllByTestId('platform-operations.item.link')).toEqual([]);
    expect(rows().map((row) => text(row, 'name'))).toEqual([
      'Hub',
      'Data volume',
      'Backup',
      'AI subscriptions',
      'Log access',
      'env-a',
      'device-y',
    ]);
    const said = rows().map((row) => row.textContent);
    expect(said[0]).toContain('version 1.2.3');
    expect(said[1]).toMatch(/Getting tight.*85.*used/);
    expect(said[2]).toMatch(/Overdue.*last good one/);
    expect(said[3]).toMatch(/Waiting.*2 need a login or a check/);
    expect(said[4]).toContain('Failed');
    expect(said[4]).not.toContain('need a login');
    // a further writer's kind and state read as neutral words, never as a code
    expect(said[5]).toMatch(/Other entry.*Another state/);
    expect(document.body.textContent).not.toMatch(/probe|odd|c0ffee|log_access/);
  });

  it('shows a registered operations source with one line that leads to the page of the sources', async () => {
    const w = await world();
    const source = (key: string, colour: string, state: string, fields: Fields = {}) =>
      item(key, colour, { kind: 'hub_env', name: key, state, ...fields });
    const ended = { stale_at: formatTime(NOW - 1), measured_at: formatTime(NOW - 180_001) };
    w.client.on(ROUTE, () =>
      answer([
        source('hub-env-a', 'red', 'unreachable', { value: { result: 'hub' } }),
        source('hub-env-b', 'grey', 'outdated', { value: { result: 'host' }, ...ended }),
        source('hub-env-c', 'grey', 'not_reported', {
          value: { result: 'odd' },
          measured_at: null,
          stale_at: null,
        }),
        source('live-a', 'green', 'passed', { kind: 'live_tests' }),
      ]),
    );
    await open(w);
    const said = (part: string) => rows().map((row) => text(row, part));
    expect(said('link')).toEqual(['hub-env-a', 'hub-env-b', 'hub-env-c', 'live-a']);
    const links = rows().map((row) => within(row).getByTestId('platform-operations.item.link').getAttribute('href'));
    expect(new Set(links)).toEqual(new Set(['/platform/operations/sources']));
    expect(said('kind')).toEqual(['Hub environment', 'Hub environment', 'Hub environment', 'Live tests']);
    // an ended result is out of date, not "last known: out of date"
    expect(said('state')).toEqual(['Not reachable', 'Out of date', 'Nothing reported yet', 'Passed']);
    expect(said('result')).toEqual(['concerns the hub', 'concerns the machine', null, null]);
    expect(said('age')[1]).toBe('3 min ago');
    expect(said('age')[2]).toBe('never');
    expect(colours()).toEqual(['red', 'grey', 'grey', 'green']);
    await pass(60_000);
    expect(colours()).toEqual(['grey', 'grey', 'grey', 'grey']);
    expect(said('state')[3]).toBe('Last known: Passed');
  });

  it('shows each firing alert with what it is about and since when, and leads to the page of the rules', async () => {
    const w = await world();
    const alert = (key: string, colour: string, ref: string, name: string, value: Fields) =>
      item(key, colour, { kind: 'alert', ref, name, state: 'firing', value });
    const since = formatTime(NOW - 3_600_000);
    w.client.on(ROUTE, () =>
      answer([
        alert('a', 'red', 'agent-hub-data-volume-critical', 'The title of the hub', {
          since,
          labels: { scope: 'platform' },
          device_name: null,
        }),
        alert('b', 'yellow', 'agent-hub-device-start-failing', 'Starts keep failing on a device', {
          since,
          labels: { device: 'id-of-a-device', vm: 'vm-a' },
          device_name: 'device-a',
          more: true,
        }),
        alert('c', 'yellow', 'rule-of-a-newer-hub', 'A new rule', { labels: { device: 'id-of-a-device' } }),
      ]),
    );
    await open(w);
    const said = (part: string) => rows().map((row) => text(row, part));
    expect(said('link')).toEqual([
      'Agent hub data volume above 90 percent',
      'Starts keep failing on a device',
      'A new rule',
    ]);
    const links = rows().map((row) => within(row).getByTestId('platform-operations.item.link').getAttribute('href'));
    expect(new Set(links)).toEqual(new Set(['/platform/alerts']));
    expect(said('kind')).toEqual(['Alert', 'Alert', 'Alert']);
    expect(said('state')).toEqual(['Firing', 'Firing', 'Firing']);
    expect(said('about')).toEqual([null, 'device-a · VM: vm-a', 'Device without a readable name']);
    expect(said('since')).toEqual(['1 h ago', '1 h ago', null]);
    expect(said('more')).toEqual([null, 'More of this rule are firing than are listed here', null]);
    expect(document.body.textContent).not.toContain('id-of-a-device');
    await pass(60_000);
    expect(colours()).toEqual(['grey', 'grey', 'grey']);
    expect(said('state')[0]).toBe('Last known: Firing');
  });

  it('says that no alert is firing only as long as the hub evaluates the rules', async () => {
    const w = await world();
    const rules = (colour: string, state: string, fields: Fields = {}) =>
      answer([item('alerts', colour, { kind: 'alerts', ref: null, name: null, state, ...fields })]);
    w.client.on(ROUTE, () => rules('green', 'ok', { value: { elsewhere: 20 } }));
    await open(w);
    expect([text(rows()[0]!, 'link'), text(rows()[0]!, 'state')]).toEqual(['Alert rules', 'No alert is firing']);
    expect(colours()).toEqual(['green']);
    // the rules the hub does not measure are a note at the green line, no state
    expect(text(rows()[0]!, 'elsewhere')).toBe('Further rules the hub does not measure: 20');
    // past the end of the evaluation the page gives no all-clear as the last known state either
    await pass(60_000);
    expect([text(rows()[0]!, 'state'), text(rows()[0]!, 'colour')]).toEqual(['Not known', 'No current data']);
    expect(document.body.textContent).not.toContain('No alert is firing');
    w.client.on(ROUTE, () => rules('grey', 'unknown', { stale_at: null }));
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    expect([text(rows()[0]!, 'state'), text(rows()[0]!, 'colour')]).toEqual(['Not known', 'No current data']);
    expect(document.body.textContent).not.toContain('No alert is firing');
    expect(text(rows()[0]!, 'elsewhere')).toBeNull();
    // measured rules without data were not judged: no all-clear, and how many of how many
    w.client.on(ROUTE, () => rules('grey', 'not_judged', { value: { not_judged: 3, rules: 40, elsewhere: 20 } }));
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    expect([text(rows()[0]!, 'state'), text(rows()[0]!, 'colour')]).toEqual([
      'Not every rule could be judged',
      'No current data',
    ]);
    expect(text(rows()[0]!, 'not-judged')).toBe('3 of the 40 rules the hub measures have no data');
    expect(text(rows()[0]!, 'elsewhere')).toBe('Further rules the hub does not measure: 20');
    expect(document.body.textContent).not.toContain('No alert is firing');
  });

  it.each([
    ['two hours behind', -2],
    ['two hours ahead', 2],
  ])('counts ages and ends on the hub’s clock while the browser’s is %s', async (_name, hours) => {
    const w = await world();
    const hub = NOW - hours * 3_600_000;
    const [measured, hourAgo] = [formatTime(hub - 300_000), formatTime(hub - 3_600_000)];
    const times = { measured_at: measured, stale_at: formatTime(hub + 60_000) };
    const alert = { kind: 'alert', ref: 'rule-a', name: 'Rule A', state: 'firing', value: { since: hourAgo } };
    const summary = { total: 2, red: 2, yellow: 0, green: 0, grey: 0, ...times };
    w.client.on(ROUTE, () =>
      answer(
        [
          item('a', 'red', { ...times, state: 'offline', value: { last_seen_at: hourAgo } }),
          item('b', 'red', { ...times, ...alert }),
        ],
        { as_of: formatTime(hub), summary },
      ),
    );
    await open(w);
    expect(rows().map((row) => text(row, 'age'))).toEqual(['5 min ago', '5 min ago']);
    expect([text(rows()[0]!, 'last'), text(rows()[1]!, 'since')]).toEqual(['1 h ago', '1 h ago']);
    // the exact time is the one the hub stored, not one moved by the difference of the clocks
    const age = within(rows()[0]!).getByTestId('platform-operations.item.age');
    fireEvent.click(within(age).getByTestId('platform-operations.item.age.toggle'));
    expect(age.querySelector('time')).toHaveAttribute('datetime', measured);
    const exact = exactTime(Date.parse(measured), { locale: 'en', timeZone: localTimeZone() });
    expect(within(age).getByTestId('platform-operations.item.age.exact')).toHaveTextContent(exact);
    await pass(59_999);
    expect(colours()).toEqual(['red', 'red']);
    await pass(1);
    expect(colours()).toEqual(['grey', 'grey']);
    expect(rows().map((row) => text(row, 'age')?.startsWith('6 min ago'))).toEqual([true, true]);
  });

  it.each([
    ['back', -3_600_000, 'red'],
    // the page cannot tell this from a sleep of the device, so the colour ends too early, never too late
    ['ahead', 3_600_000, 'grey'],
  ])('keeps every age when the browser’s clock is set %s after the page loaded', async (_name, step, colour) => {
    const w = await world();
    const hourAgo = formatTime(NOW - 3_600_000);
    const times = { measured_at: formatTime(NOW - 300_000), stale_at: formatTime(NOW + 600_000) };
    const alert = { kind: 'alert', ref: 'rule-a', name: 'Rule A', state: 'firing', value: { since: hourAgo } };
    w.client.on(ROUTE, () =>
      answer([
        item('a', 'red', { ...times, state: 'offline', value: { last_seen_at: hourAgo } }),
        item('b', 'red', { ...times, ...alert }),
      ]),
    );
    await open(w);
    const ages = () => [...rows().map((row) => text(row, 'age')), text(rows()[0]!, 'last'), text(rows()[1]!, 'since')];
    expect(ages()).toEqual(['5 min ago', '5 min ago', '1 h ago', '1 h ago']);
    act(() => void vi.setSystemTime(NOW + step));
    await pass(60_000);
    expect(ages()).toEqual(['6 min ago', '6 min ago', '1 h ago', '1 h ago']);
    expect(colours()).toEqual([colour, colour]);
    await pass(539_999);
    expect(colours()).toEqual([colour, colour]);
    await pass(1);
    expect(colours()).toEqual(['grey', 'grey']);
    expect(reads(w)).toHaveLength(1);
  });

  it('ends a colour that ended while the device slept, also when the read after it fails', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    await open(w);
    vi.setSystemTime(NOW + 3_600_000); // only the browser's clock knows of the sleep
    w.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    expect(colours()).toEqual(['grey']);
    expect(figure('green')).toHaveTextContent('–');
  });

  it('names the exact time of what the hub dated in its future, never a time to come', async () => {
    const w = await world();
    const future = NOW + 7_200_000;
    const times = { measured_at: formatTime(future), stale_at: formatTime(NOW) };
    const firing = { kind: 'alert', ref: 'rule-a', name: 'Rule A', state: 'firing' };
    w.client.on(ROUTE, () =>
      answer([
        item('a', 'grey', { ...times, state: 'offline', value: { last_seen_at: times.measured_at } }),
        item('b', 'grey', { ...times, ...firing, value: { since: times.measured_at } }),
        item('c', 'green', { measured_at: formatTime(NOW + 1_000) }),
      ]),
    );
    await open(w);
    const exact = exactTime(future, { locale: 'en', timeZone: localTimeZone() });
    expect(rows().map((row) => text(row, 'age'))).toEqual([exact, exact, 'now']);
    expect([text(rows()[0]!, 'last'), text(rows()[1]!, 'since')]).toEqual([exact, exact]);
    expect(text(rows()[0]!, 'state')).toBe('Last known: Offline');
    expect(document.body.textContent).not.toMatch(/\bin \d/);
  });

  it('is never green past the end of a measurement, also when no newer read succeeds', async () => {
    const w = await world();
    const first = answer([item('a', 'green'), item('b', 'red', { stale_at: formatTime(NOW + 600_000) })]);
    w.client.on(ROUTE, () => first);
    await open(w);
    w.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass(59_999);
    expect(colours()).toEqual(['green', 'red']);
    expect(figure('green')).toHaveTextContent('1');
    await pass(1);
    expect(colours()).toEqual(['grey', 'red']);
    expect(rows().map((row) => text(row, 'state'))).toEqual(['Last known: Online', 'Online']);
    expect(rows().map((row) => text(row, 'colour'))).toEqual(['No current data', 'Bad']);
    // the numbers of the hub ended with it: a dash, never a number the page counts
    expect(figure('green')).toHaveTextContent('–');
    expect(screen.getByTestId('platform-operations.failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('asks for nothing by a timer: the frame brings the renewed times and ends a failure', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    await open(w);
    const frame = async () => {
      act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
      await pass();
    };
    for (let renewed = 0; renewed < 4; renewed += 1) {
      await pass(15_000);
      await frame();
    }
    await pass(59_999); // two minutes after the first measurement the last one still holds
    expect(colours()).toEqual(['green']);
    await pass(1);
    expect(colours()).toEqual(['grey']);
    await pass(600_000);
    expect(reads(w)).toHaveLength(5); // the opening and the four frames, nothing else
    w.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    await frame();
    await pass(600_000);
    expect(reads(w)).toHaveLength(6);
    expect(screen.getByTestId('platform-operations.failed')).toBeVisible();
    w.client.on(ROUTE, () => answer([item('a', 'yellow')]));
    await frame();
    expect(colours()).toEqual(['yellow']);
    expect(screen.queryByTestId('platform-operations.failed')).toBeNull();
  });

  it('reads on the frame and on a reconnect, and an answer that was overtaken is dropped', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    await open(w);
    let late: (body: Fields) => void = () => undefined;
    w.client.on(ROUTE, () => new Promise((resolve) => (late = resolve)));
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    w.client.on(ROUTE, () => answer([item('a', 'red', { state: 'offline' })]));
    act(() => w.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await pass();
    expect(reads(w)).toHaveLength(3);
    expect(colours()).toEqual(['red']);
    late(answer([item('a', 'green')]));
    await pass();
    expect(colours()).toEqual(['red']);
  });

  it('says why it could not read and reads again on request', async () => {
    const w = await world();
    w.client.on(ROUTE, () => ({ items: null }));
    await open(w);
    expect(screen.getByTestId('platform-operations.failed')).toHaveAttribute('data-code', 'unavailable');
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    fireEvent.click(screen.getByTestId('platform-operations.reload'));
    await pass();
    expect(rows()).toHaveLength(1);
  });

  it('leads to every item with the number of the hub', async () => {
    const w = await world();
    const ten = Array.from({ length: 10 }, (_, n) => item(`d${n}`, 'green'));
    const whole = answer(ten);
    w.client.on(ROUTE, () => ({ ...whole, truncated: true, summary: { ...(whole.summary as Fields), total: 23 } }));
    await open(w);
    expect(rows()).toHaveLength(10);
    const link = screen.getByTestId('platform-operations.overview.show-all');
    expect(link).toHaveAttribute('href', ALL);
    expect(link).toHaveAttribute('data-total', '23');
  });
});

describe('the list of every item', () => {
  it('stands by kind, or with the worst first, both as the hub orders them', async () => {
    const w = await world();
    const [good, bad] = [item('a', 'green'), item('b', 'red', { state: 'offline' })];
    w.client.on(ROUTE, (_body, target) => answer(String(target).includes('order=kind') ? [good, bad] : [bad, good]));
    await open(w, ALL);
    expect(colours()).toEqual(['green', 'red']);
    expect(screen.getByTestId('platform-operations.all.count')).toHaveAttribute('data-count', '2');
    expect(screen.queryByTestId('platform-operations.truncated')).toBeNull();
    fireEvent.change(screen.getByTestId('platform-operations.all.sort'), { target: { value: 'state' } });
    await pass();
    expect(colours()).toEqual(['red', 'green']);
    expect(reads(w)).toEqual([
      '/v1/platform/operations?order=kind&limit=500',
      '/v1/platform/operations?order=state&limit=500',
    ]);
    expect(screen.getByTestId('platform-operations.all.back')).toHaveAttribute('href', PAGE);
  });

  it('says that the hub cut it, and keeps what it shows beside a failed read', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')], { truncated: true, summary: null }));
    await open(w, ALL);
    expect(screen.getByTestId('platform-operations.truncated')).toHaveTextContent('only the first 500 entries');
    expect(screen.queryByTestId('platform-operations.all.count')).toBeNull();
    w.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    expect(screen.getByTestId('platform-operations.failed')).toBeVisible();
    expect(rows()).toHaveLength(1);
  });

  it('names the hub’s number of items beside the bound, until that number is old', async () => {
    const w = await world();
    const whole = answer([item('a', 'green')]);
    w.client.on(ROUTE, () => ({ ...whole, truncated: true, summary: { ...(whole.summary as Fields), total: 1234 } }));
    await open(w, ALL);
    const note = screen.getByTestId('platform-operations.truncated');
    expect(note).toHaveTextContent(/only the first 500 of 1.?234 entries/);
    await pass(60_000);
    expect(note).toHaveTextContent('only the first 500 entries');
  });

  const SEARCH = 'POST /v1/platform/operations/search';
  const type = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } });

  it.each(['en', 'de'] as const)('finds a device without a name by the whole label it shows (%s)', async (locale) => {
    const w = await world();
    const unnamed = item('a', 'green', { name: null, value: { reasons: [], number: 1501 } });
    w.client.on(ROUTE, () => answer([unnamed]));
    w.client.on(SEARCH, () => answer([unnamed]));
    await open(w, ALL, locale);
    const label = text(rows()[0]!, 'link')!;
    const words = { en: 'Device without a readable name · no. ', de: 'Gerät ohne lesbaren Namen · Nr. ' };
    expect(label.startsWith(words[locale])).toBe(true);
    type(label);
    await pass(300);
    expect(w.client.of(SEARCH).at(-1)!.body).toMatchObject({ q: label, numbered: '1501' });
  });

  it.each([
    ['en', 'Rack · no. 7'],
    ['de', 'Rack · Nr. 7'],
  ] as const)('asks for a label as it stands and as a name with its number (%s)', async (locale, label) => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green', { name: label })]));
    w.client.on(SEARCH, () => answer([item('a', 'green', { name: label })]));
    await open(w, ALL, locale);
    type(text(rows()[0]!, 'link')!); // the device's own name, which reads like the label of the seventh "Rack"
    await pass(300);
    expect(w.client.of(SEARCH).at(-1)!.body).toMatchObject({ q: label, numbered: 'Rack 7' });
  });

  it('searches every item of the hub, also one the list cuts, and says no number of its own', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'red', { state: 'offline' })], { truncated: true }));
    w.client.on(SEARCH, () => answer([item('needle', 'green')], { truncated: true }));
    await open(w, ALL);
    expect(document.body.textContent).not.toContain('device-needle');
    type('nee');
    type('offline');
    expect(w.client.of(SEARCH)).toHaveLength(0);
    await pass(300); // once the typing rests
    expect(w.client.of(SEARCH).map((call) => call.body)).toEqual([
      { q: 'offline', order: 'kind', limit: 500, kinds: [], states: ['offline'], rules: [] },
    ]);
    expect(text(rows()[0]!, 'link')).toBe('device-needle');
    expect(screen.queryByTestId('platform-operations.all.count')).toBeNull();
    expect(screen.getByTestId('platform-operations.truncated')).toHaveTextContent('only the first 500 entries');
    act(() => void applyFrame(w.store, 'platform_operations', {}, 0));
    await pass();
    expect(w.client.of(SEARCH)).toHaveLength(2); // the live frame reads the search again
    expect(reads(w)).toHaveLength(1);
    type('device-a · no. 1,501'); // as the page shows the number of one of several equal names
    await pass(300);
    const label = { q: 'device-a · no. 1,501', numbered: 'device-a 1501' };
    expect(w.client.of(SEARCH).at(-1)!.body).toMatchObject(label);
    w.client.on(SEARCH, () => answer([]));
    type('nothing like it');
    await pass(300);
    expect(screen.getByTestId('platform-operations.all.none')).toBeVisible();
    expect(screen.queryByTestId('platform-operations.empty')).toBeNull();
    type('');
    await pass(300);
    expect(rows()).toHaveLength(1);
    expect(reads(w)).toHaveLength(2);
  });

  it('reads the whole list and offers no search where the hub does not know it', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    w.client.on(SEARCH, () => {
      throw new HubError('not_found', 404);
    });
    await open(w, `${ALL}#q=needle`);
    await pass();
    expect(rows()).toHaveLength(1);
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(screen.queryByTestId('platform-operations.failed')).toBeNull();
    expect(w.client.of(SEARCH)).toHaveLength(1);
  });

  it('never shows what was read for another search', async () => {
    const w = await world();
    w.client.on(ROUTE, () => answer([item('a', 'green')]));
    w.client.on(SEARCH, () => {
      throw new HubError('unavailable', 503);
    });
    await open(w, ALL);
    type('needle');
    await pass(300);
    expect(rows()).toHaveLength(0);
    expect(screen.getByTestId('platform-operations.failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('speaks German', async () => {
    const w = await world();
    const quiet = item('alerts', 'green', { kind: 'alerts', ref: null, name: null, state: 'ok' });
    const rule = { kind: 'alert', ref: 'rule-a', name: 'Regel A', state: 'firing', value: { labels: {}, more: true } };
    w.client.on(ROUTE, () => answer([item('a', 'yellow', { state: 'paused' }), quiet, item('b', 'red', rule)]));
    await open(w, ALL, 'de');
    expect([text(rows()[1]!, 'link'), text(rows()[1]!, 'state')]).toEqual(['Alarmregeln', 'Kein Alarm ausgelöst']);
    expect([text(rows()[2]!, 'kind'), text(rows()[2]!, 'state')]).toEqual(['Alarm', 'Ausgelöst']);
    expect(text(rows()[2]!, 'more')).toBe('Von dieser Regel sind mehr ausgelöst, als hier stehen');
    expect(text(rows()[0]!, 'colour')).toBe('Eingeschränkt');
    expect(text(rows()[0]!, 'state')).toBe('Pausiert');
    expect(screen.getByTestId('platform-operations.all.title')).toHaveTextContent('Alles im Betrieb');
  });
});
