// U-WEB-ui-start-net-free (06-web.md section 4.0, ADR-1189): the start page `/o/:org` while the hub has the switch
// `start_net_free` on – the figure "Net free (DFX Workspace)" and the chart "Net free over time" as "My subscriptions"
// shows them, from the same hub answer and the same reads, in the compact form of the owner's tidy-up of 2026-12-15 (the
// figure in the row of the controls, no milestones "When free again", the control "Data table" out of sight until
// focused, the heading for screen readers only, no link to "My subscriptions"), and the overview of the tasks as the
// hub's numbers without a task; a user without a subscription, a failed read with "Reload", the loading state and a
// locked session as on "My subscriptions"; off, the route shows the situation view of before as it was. The tests set
// the switch themselves (never the shipped value). uPlot is replaced here as in `subscription-history.test.tsx`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { Prefs } from '../../src/core/account/prefs';
import { orgSection, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { CollapseLocksProvider } from '../../src/ui/calm/collapse';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { START_DEVICE_CAPACITY } from '../../src/core/monitoring/start-switch';
import { DEVICE_CAPACITY_CHARTS, START_NET_FREE, WORK_MANAGEMENT } from '../../src/core/work/features';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { START_MORE, START_TILES } from '../../src/ui/screens/home/NetFreeTasks';
import { MORE_TILES, SUMMARY_TILES } from '../../src/ui/screens/home/Overview';
import { StartScreen } from '../../src/ui/screens/home/routes';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import {
  account,
  asked,
  assertServedPair,
  factor,
  figure,
  hubLines,
  iso,
  listedReading,
  preview,
  SUMMARY,
  variant,
} from '../core/subscriptions/answer';
import { mount } from './chat-world';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; labels: readonly string[] }) => (
    <p data-testid="uplot">{`${props.title}: ${props.labels.join(', ')}`}</p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const SUB = '0190f000-0000-7000-8000-000000000601';
const LIST = 'GET /v1/me/subscriptions';
const ACROSS_PATH = '/v1/me/attention/summary';
const ACROSS = `GET ${ACROSS_PATH}`;

/** The measured subscription's one reading (5 minutes old): the 5 hours at 91.9 % used, which reset in 3 hours
 *  (`RESET`), and the week of Fable at 50 % used, which resets in 2 days (`WEEK_RESET`). The general variant leaves the
 *  week of Fable out of the reading (`for_fable`): its figure is the 5 hours alone, 8.1 % (`FREE`). The variant `fable`
 *  counts both (`factors`): 8.1 % of 50 %, 4.05 % (`FABLE_FREE`), with the reset of the 5 hours, its tightest window
 *  (`tightest_reset`). The page shows the general variant, so a page that read the variant `fable` would show 4.05 %. */
const FREE = 8.1;
const FABLE_FREE = 4.05;
const RESET = NOW + 3 * 3_600_000;
const WEEK_RESET = NOW + 2 * 86_400_000;
const FABLE_WEEK = 'weekly:claude-fable-5-2';
const READ_AT = NOW - 5 * 60_000;
/** When the subscription was stored: before every reading and every measured step of its course. */
const CREATED = NOW - 30 * 86_400_000;

/** Two further subscriptions of the user that ask their owner to log them in again: stored before `SUB` (so after it
 *  in the hub's order of the records, `owner_records`), never measured, each with the need its device stored, which
 *  names a blocker (`need_of`). They are the hub's `owner_requests` of the summary and its 2 `subscription_requests` of
 *  the tile "Needs a decision" (`owner_keys`). */
const ASKING = [
  { id: '0190f000-0000-7000-8000-000000000602', name: 'Night', created: CREATED - 86_400_000 },
  { id: '0190f000-0000-7000-8000-000000000603', name: 'Spare', created: CREATED - 2 * 86_400_000 },
];
const ASKING_KEYS = ASKING.map(({ id }) => id);
const NEED = { cause: 'token_expired', blocker: 'manual', since: iso(NOW - 3_600_000) };

/** The hub's counters over every org of the user (HOME-TOTALS): a different number per situation, so each figure shows
 *  the field of its own situation. */
const COUNTERS = {
  needs_decision: 2,
  needs_decision_mine: 1,
  blocked: 3,
  working: 9,
  done_since: 4,
  open_working: 9,
  open_waiting: 2,
  open_no_agent: 5,
  closed_since: 11,
  open_answer: 1,
  open_person: 2,
  open_merge: 3,
  open_decision: 4,
  open_stuck: 5,
  open_paused: 6,
  open_result: 7,
  open_todo: 8,
  open_total: 45,
};

/** The number each figure shows: the hub's counter of its situation, "Needs a decision" with the hub's 2 subscriptions
 *  that need their owner (`subscription_requests`). */
const SHOWN: Readonly<Record<string, string>> = {
  answer: '1',
  person: '2',
  merge: '3',
  decision: '6',
  stuck: '5',
  result: '7',
  paused: '6',
  todo: '8',
  working: '9',
  done: '11',
};

/** The course the hub gives for the window asked for: every step, the newest two measured; without a figure (`null`, a
 *  subscription without a reading) every step without a value, as the hub keeps no sample without a reading. */
const course = (target: string, free: number | null) => {
  const query = new URLSearchParams(target.split('?')[1]);
  if (!query.has('since')) return null;
  const since = Date.parse(query.get('since')!);
  const until = Date.parse(query.get('until')!);
  const step = Number(query.get('step')) * 1000;
  const x = Array.from({ length: (until - since) / step }, (_, index) => since + index * step);
  return {
    since: iso(since),
    until: iso(until),
    step: step / 1000,
    x: x.map(iso),
    lines: [
      {
        category: 'workspace',
        provider: 'claude',
        values: x.map((_, index) => (free === null ? null : ([30, free][index - x.length + 2] ?? null))),
      },
    ],
  };
};

/** Where a line of a preview first reaches 50, 75 and 100 %, as the hub's `milestones` gives them: null for a line
 *  without any value. */
const milestonesOf = (x: readonly number[], values: readonly (number | null)[]) =>
  values.every((value) => value === null)
    ? null
    : [50, 75, 100].map((mark) => {
        const index = values.findIndex((value) => value !== null && value >= mark);
        return { mark, at: index < 0 ? null : iso(x[index]!) };
      });

/** How the measured subscription recovers over `length` ms from now in a variant, as the hub's `preview` gives it for a
 *  usable one: each window back at 100 % from its reset on (`outlook`), so the general variant goes from 8.1 % to
 *  100 % at `RESET`, and the variant `fable` from 4.05 % to 50 % at `RESET` (the week of Fable still half used) and to
 *  100 % at `WEEK_RESET`; a change after the end is left out, the end is a point, its milestones (`milestonesOf`) and
 *  nothing held. */
const recovery = (fable: boolean, length: number) => {
  const end = NOW + length;
  const steps: readonly (readonly [number, number])[] = fable
    ? [
        [NOW, FABLE_FREE],
        [RESET, 50],
        [WEEK_RESET, 100],
      ]
    : [
        [NOW, FREE],
        [RESET, 100],
      ];
  const inside = steps.filter(([at]) => at < end);
  const x = [...inside.map(([at]) => at), end];
  const values = [...inside.map(([, value]) => value), inside.at(-1)![1]];
  return preview(
    NOW,
    [{ category: 'workspace', provider: 'claude', values, milestones: milestonesOf(x, values), held: [] }],
    x,
    length,
  );
};

/** The chart's preview as long as its range (`ahead`), which every read with a course asks for and the hub then always
 *  sends (`preview(..., ahead)`): measured, the variant's `recovery` over that length (`fable` null: no figure); without
 *  a figure the lines of `rows` without a value and without milestones, as `hubLines` gives them. */
const ahead = (target: string, fable: boolean | null, rows = [account(SUB)]) => {
  const query = new URLSearchParams(target.split('?')[1]);
  if (!query.has('ahead')) return null;
  const length = Number(query.get('ahead')) * 1000;
  return fable === null ? preview(NOW, hubLines(NOW, rows), undefined, length) : recovery(fable, length);
};

/** The measured subscription as the hub's `subscription` gives it in a variant: usable, its figure the product of its
 *  counted windows (`account_free`) with the reset of the tightest one (`tightest_reset`, the 5 hours in both), and its
 *  counted windows as factors - the general variant without the week of Fable (`for_fable` drops it from the reading,
 *  so it is no uncounted window either), the variant `fable` with it as a second binding factor. */
const measuredRow = (fable: boolean) =>
  account(SUB, {
    measured_at: iso(READ_AT),
    state: 'usable',
    figure: figure(fable ? FABLE_FREE : FREE, true, RESET),
    factors: [factor('five_hour', 91.9, RESET, FREE), ...(fable ? [factor(FABLE_WEEK, 50, WEEK_RESET, 50)] : [])],
  });

/** The rows of the two subscriptions that ask their owner (`ASKING`): verified, without a reading, so without a figure
 *  and left out of the headline as `unmeasured`, but counted in "DFX Workspace". */
const ASKING_ROWS = ASKING_KEYS.map((key) => account(key));

/** The figures of the user's subscriptions in a variant, in the hub's order of the rows: the measured one, then the two
 *  that ask - their sections and orders as the hub computes them for the rows (`variant`), the course and the chart's
 *  preview for the window asked for, and the `recovery` over the next 7 days with its milestones, which "My
 *  subscriptions" shows as "When free again"; only the measured one has a figure, so the headline and every line are
 *  its own. */
const measured = (target: string, fable: boolean) =>
  variant(NOW, [measuredRow(fable), ...ASKING_ROWS], {
    preview: recovery(fable, 7 * 86_400_000),
    ahead: ahead(target, fable),
    history: course(target, fable ? FABLE_FREE : FREE),
  });

/** The figures of the hub in a variant: `measured`, or without a headline the subscription without a reading yet beside
 *  the two that ask, as the hub gives them - no figure, every part left out as `unmeasured`, so "DFX Workspace" has no
 *  headline (`assertHubAnswer` refuses a headline of null beside a part with a figure), and its course and the chart's
 *  preview the same steps without a value. */
const figures = (target: string, withHeadline: boolean, fable: boolean) => {
  if (withHeadline) return measured(target, fable);
  const rows = [account(SUB), ...ASKING_ROWS];
  return variant(NOW, rows, { ahead: ahead(target, null, rows), history: course(target, null) });
};

/** The figures of a user without a subscription: no section and no line, and for a read with a course its steps and
 *  the chart's preview without a line. */
const none = (target: string) => {
  const steps = course(target, null);
  return variant(NOW, [], { ahead: ahead(target, null, []), history: steps === null ? null : { ...steps, lines: [] } });
};

/** The hub's answer to a read of the summary with the variants `of` gives (`of(true)`: the variant `fable`): only the
 *  variant asked for (`variant`, the other one null; both without it), and in every answer `owner_requests`, the keys
 *  of the subscriptions that ask their owner (`asking`) in the order of the rows. */
const summaryOf = (
  target: string,
  of: (fable: boolean) => ReturnType<typeof variant>,
  asking: readonly string[] = ASKING_KEYS,
) => {
  const only = new URLSearchParams(target.split('?')[1]).get('variant');
  const general = only === 'fable' ? null : of(false);
  const fable = only === 'general' ? null : of(true);
  const found = asked(NOW, asking, general ?? fable!, fable ?? general!);
  return { ...found, general, fable };
};

/** The state of the measured subscription in the list (`further_state`): usable, bound by its 5 hours, no release. */
const USABLE = { usable: true, binding: 'five_hour', release: null };

/** The tile of the counters over every org (`GET /v1/me/attention/summary`) with the hub's number of the user's
 *  subscriptions that ask their owner (`subscription_requests`, `owner_keys` of the same records as the summary). */
const across = (t: CredWorld, requests: number) =>
  t.client.on(ACROSS, () => ({
    total: COUNTERS,
    orgs: [{ org_id: t.org, summary: COUNTERS }],
    subscription_requests: requests,
  }));

/** A list item of a record of the user as `rows_for` gives it (`subscription_meta` and the rest). */
const listItem = (t: CredWorld, id: string, created: number, rest: Record<string, unknown>) => ({
  id,
  owner_id: t.me.id,
  primary: false,
  version: 1,
  epoch: 1,
  created_at: iso(created),
  updated_at: iso(created),
  duplicate: false,
  ...rest,
});

/** A user with three subscriptions of their own - the measured one and the two that ask (`ASKING`) -: the list as the
 *  hub's `rows_for` gives it beside the summary `figures` gives, in the hub's order of the records (`owner_records`):
 *  the measured one with the reading both variants come from (`listedReading`) and its state, no need; the two without
 *  a reading and without a state, each with its need; checked as a pair (`assertServedPair`). The tile counts the two
 *  (`across`). */
async function world(options: { headline?: boolean; on?: boolean } = {}): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  switchTo(t, options.on ?? true);
  const withHeadline = options.headline ?? true;
  const state = withHeadline ? USABLE : null;
  t.client.on(LIST, () => ({
    subscriptions: [
      // stored before its readings: the hub keeps a reading only of a record that exists (`UPSERT_READING`)
      listItem(t, SUB, CREATED, {
        reading: listedReading(
          summaryOf(SUMMARY, (fable) => figures(SUMMARY, withHeadline, fable)),
          SUB,
        ),
        state,
        fable_state: state,
        need: null,
      }),
      ...ASKING.map(({ id, created }) =>
        listItem(t, id, created, { reading: null, state: null, fable_state: null, need: NEED }),
      ),
    ],
  }));
  for (const { id, name } of [{ id: SUB, name: 'Team' }, ...ASKING]) {
    const record = await storedRecord(t, KIND, { ...SUBSCRIPTION, name, use: { pool: true, orgs: [] } }, { id });
    t.client.on(`GET /v1/subscriptions/${id}`, () => ({ owner_id: t.me.id, primary: false, record }));
  }
  t.client.on(SUMMARY, (_body, target) => summaryOf(target, (fable) => figures(target, withHeadline, fable)));
  across(t, ASKING.length);
  await assertServedPair(t.client);
  return t;
}

/** The hub's switch, as `GET /v1/config` publishes it: set by the test itself. */
function switchTo(t: CredWorld, on: boolean): void {
  t.store.update('config', (config) => ({
    ...config,
    config: { ...config.config, features: { [START_NET_FREE]: on } } as never,
  }));
}

const PAGES = [
  { path: '/o/:org', element: <StartScreen /> },
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/login', element: <p data-testid="login">login</p> },
  { path: '/o/:org/situation', element: <p data-testid="situation">situation</p> },
  { path: '/o/:org/people', element: <p data-testid="people">people</p> },
  { path: '/o/:org/w/:wg', element: <p data-testid="workgroup">workgroup</p> },
];

const start = (t: CredWorld, locale: 'en' | 'de' = 'en') => mount(t, PAGES, `/o/${t.org}`, locale);

beforeEach(async () => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
  await preloadScreens();
});
afterEach(() => vi.useRealTimers());

describe('the start page of net free', () => {
  it('shows the figure and the chart of "My subscriptions" from the same hub answer, in German, and the tasks as figures', async () => {
    const t = await world();
    const { router } = start(t, 'de');
    const page = await screen.findByTestId('home.netfree');
    const free = await screen.findByTestId('home.netfree.overview.figure.free');
    expect(free).toHaveTextContent('Netto frei (DFX Workspace)8,1 %');
    // one figure of net free, beside the controls of its chart
    expect(screen.getByTestId('home.netfree.overview.figures').children).toHaveLength(1);
    const chart = screen.getByTestId('home.netfree.chart');
    // the chart is the one region of that name; the section around it takes no second name
    expect(chart).toContainElement(await screen.findByRole('region', { name: 'Netto frei im Verlauf' }));
    expect(chart).not.toHaveAttribute('aria-label');
    const drawn = screen.getByTestId('monitoring.chart');
    expect(free.compareDocumentPosition(drawn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(await within(chart).findByTestId('uplot')).toHaveTextContent(
      'Netto frei im Verlauf: DFX Workspace · Claude',
    );
    // the general variant, no switch "Fable", no token use, no list, no task, no composer
    expect(screen.queryByTestId('subscriptions.fable')).toBeNull();
    expect(screen.queryByTestId('subscriptions.hours')).toBeNull();
    expect(screen.queryByTestId('subscriptions.rows')).toBeNull();
    for (const gone of ['overview', 'attention.compose', 'agents.switch', 'home.subscriptions'])
      expect(screen.queryByTestId(gone)).toBeNull();
    // the links of the page: "Capture task" and "New task with agent" of the head, the members of the organization
    // card, the subscriptions of the card "Model availability", the reader's own tasks of the card "My tasks", and the numbers of the situations behind "More
    // situations", each to its sub-page - nothing else (the rows of the cards link their tasks)
    const links = () =>
      [...page.querySelectorAll('a')].map((link) => link.getAttribute('href')!).filter((href) => !href.includes('/t/'));
    const head = [
      `/o/${t.org}/tasks?capture=1`,
      `/o/${t.org}?new=1`,
      `/o/${t.org}/members`,
      // "AI subscriptions" in the head of the card "Model availability" (the prototype's Home)
      '/subscriptions',
      `/o/${t.org}/tasks?mine=1`,
    ];
    expect(links()).toEqual(head);
    fireEvent.click(screen.getByTestId('home.netfree.tasks.more.toggle'));
    expect(links()).toEqual([
      ...head,
      ...[...SUMMARY_TILES.slice(0, 5), ...START_MORE].map((tile) => `/o/${t.org}/situation?show=${tile}`),
    ]);
    // "My subscriptions" shows the same text of the same answer
    const shown = free.textContent;
    await act(() => router.navigate('/subscriptions'));
    // the same characters, the narrow space of the locale included
    expect((await screen.findByTestId('subscriptions.overview.figure.free')).textContent).toBe(shown);
    // the reads: those of "My subscriptions", the counters of the situation view of before, the counters of the
    // organization card (the five task states) and the attention list of "Waiting for you", no other route
    const reads = t.client.calls.map((call) => call.target.split('?')[0]!);
    const counts = `/v1/orgs/${t.org}/tasks/counts`;
    const waiting = `/v1/orgs/${t.org}/attention`;
    expect(reads.filter((read) => read.startsWith('/v1/orgs/') || read.includes('/attention'))).toEqual(
      reads.filter((read) => read === ACROSS_PATH || read === counts || read === waiting),
    );
    expect(reads).toContain(ACROSS_PATH);
    expect(reads).toContain(counts);
  });

  it('gives the chart its range, its preview, its data table and keyboard as on "My subscriptions"', async () => {
    const t = await world();
    start(t);
    const chart = await screen.findByTestId('home.netfree.chart');
    await within(chart).findByTestId('uplot');
    expect(chart).toContainElement(screen.getByRole('region', { name: 'Net free over time' }));
    const switcher = within(chart).getByRole('radiogroup', { name: 'Time range' });
    expect(within(chart).getByTestId('subscriptions.history.range.label')).toHaveTextContent('Time range');
    expect(within(chart).getByTestId('subscriptions.preview.switch')).toBeChecked();
    // the preview's sentence behind the (i) beside the title
    expect(within(chart).getByTestId('subscriptions.preview.note')).toBeInTheDocument();
    // the data table with the exact values, opened by its control (out of sight until focused, `quiet`)
    fireEvent.click(within(chart).getByTestId('subscriptions.preview.switch'));
    expect(within(chart).queryByTestId('subscriptions.preview.note')).toBeNull();
    fireEvent.click(within(chart).getByRole('button', { name: 'Data table' }));
    expect(within(chart).getAllByTestId('monitoring.chart.table.row')[0]).toHaveTextContent(/8.1%$/);
    // the range by arrow key: the summary is read again with the window of the new range
    const reads = t.client.of(SUMMARY).length;
    expect(within(chart).getByTestId('subscriptions.history')).toHaveAttribute('data-range', '24h');
    fireEvent.keyDown(switcher, { key: 'ArrowRight' });
    expect(within(chart).getByTestId('subscriptions.history')).toHaveAttribute('data-range', '7d');
    expect(within(chart).getByTestId('subscriptions.history.range.7d')).toHaveFocus();
    await waitFor(() => expect(t.client.of(SUMMARY).length).toBeGreaterThan(reads));
    expect(await within(chart).findByTestId('uplot')).toBeVisible();
  });

  it('says "–" without a headline of DFX Workspace, as "My subscriptions" does', async () => {
    const t = await world({ headline: false });
    start(t);
    expect(await screen.findByTestId('home.netfree.overview.figure.free')).toHaveTextContent(
      /^Net free \(DFX Workspace\)–$/,
    );
  });

  it('shows a user without a subscription the empty text of "My subscriptions" and the overview of the tasks', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, (_body, target) => summaryOf(target, () => none(target), []));
    // without a subscription none asks its owner, in the tile neither
    across(t, 0);
    await assertServedPair(t.client);
    start(t);
    expect(await screen.findByTestId('home.netfree.empty')).toHaveTextContent(
      'No subscription yet. Add one and the platform logs it in and measures it for you.',
    );
    expect(screen.queryByTestId('home.netfree.overview')).toBeNull();
    expect(screen.queryByTestId('home.netfree.chart')).toBeNull();
    // the card keeps its head with the way to the subscriptions
    expect(screen.getByTestId('home.netfree.subscriptions')).toHaveAttribute('href', '/subscriptions');
  });

  it('says that the subscriptions are read, then a failed read with its reason and "Reload"', async () => {
    const t = await world();
    let fail = true;
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body, target) => {
      await held;
      if (fail) throw new HubError('unavailable', 503);
      return served(body, target);
    });
    start(t);
    expect(await screen.findByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    expect(screen.queryByTestId('home.netfree.overview')).toBeNull();
    await act(async () => release());
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('home.netfree.overview')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('home.netfree.overview.figure.free')).toHaveTextContent('8.1%');
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
  });

  it('says the loading and the failed read in German, with the texts of "Meine Abos"', async () => {
    const t = await world();
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    t.client.on(SUMMARY, async () => {
      await held;
      throw new HubError('unavailable', 503);
    });
    start(t, 'de');
    expect(await screen.findByTestId('subscriptions.loading')).toHaveTextContent(/^Abos werden geladen…$/);
    await act(async () => release());
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveTextContent(/^Die Abos konnten nicht geladen werden: .+ Neu laden$/);
    expect(screen.getByTestId('subscriptions.reload')).toHaveTextContent(/^Neu laden$/);
  });

  it('opens "New task" of the workgroup the old composer preselected for `?new=1`', async () => {
    const t = await world();
    // a second workgroup the user writes, whose ID sorts before the default one: the default workgroup still comes first
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: '0190f000-0000-7000-8000-000000000001', epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    const { router } = mount(t, PAGES, `/o/${t.org}?new=1`);
    expect(await screen.findByTestId('workgroup')).toBeInTheDocument();
    expect(`${router.state.location.pathname}${router.state.location.search}`).toBe(`/o/${t.org}/w/${t.wg}?new=1`);
  });

  it('shows a failed read of the list with "Reload", which reads the list again', async () => {
    const t = await world();
    let fail = true;
    const served = t.client.routes.get(LIST)!;
    t.client.on(LIST, (body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return served(body, target);
    });
    start(t);
    await screen.findByTestId('subscriptions.load-failed');
    const reads = t.client.of(LIST).length;
    fail = false;
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    await waitFor(() => expect(t.client.of(LIST).length).toBeGreaterThan(reads));
    expect(await screen.findByTestId('home.netfree.overview.figure.free')).toHaveTextContent('8.1%');
  });

  it('opens the list an address of the situation view of before names', async () => {
    const t = await world();
    const { router } = mount(t, PAGES, `/o/${t.org}?show=done`);
    expect(await screen.findByTestId('situation')).toBeInTheDocument();
    expect(`${router.state.location.pathname}${router.state.location.search}`).toBe(`/o/${t.org}/situation?show=done`);
    await act(() => router.navigate(`/o/${t.org}?by=person`));
    expect(await screen.findByTestId('people')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/o/${t.org}/people`);
    // the switch "By person" of before kept the situation in the address: "By person" wins, as it did there
    await act(() => router.navigate(`/o/${t.org}?show=stuck&by=person`));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/people`));
    expect(router.state.location.search).toBe('');
    expect(screen.queryByTestId('situation')).toBeNull();
    // any other address of the start page shows the page
    await act(() => router.navigate(`/o/${t.org}?by=situation`));
    expect(await screen.findByTestId('home.netfree')).toBeInTheDocument();
  });

  it('signs a locked session in again and comes back', async () => {
    const t = await world();
    setPhase(t.store, 'locked');
    const { router } = start(t);
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe(`?next=${encodeURIComponent(`/o/${t.org}`)}`);
  });
});

describe('the organization card of the start page', () => {
  it('opens under a tile exactly the tasks the hub counts for it, "Finished today" with the hub filter done_today', async () => {
    const t = await world();
    start(t);
    const listed = (query: string) =>
      t.client.calls.some((call) => call.target.startsWith(`/v1/workgroups/${t.wg}/tasks?${query}`));
    fireEvent.click(await screen.findByTestId('home.org-card.tile.waiting'));
    expect(screen.getByTestId('home.org-card.tile.waiting')).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(listed('work_state=waiting')).toBe(true));
    // the counters are read without `tz`: the list of "Finished today" takes the hub's UTC day, as `done_today` counts
    fireEvent.click(screen.getByTestId('home.org-card.tile.done'));
    await waitFor(() => expect(listed('done_today=UTC')).toBe(true));
    expect(screen.getByTestId('home.org-card.result')).toBeInTheDocument();
    expect(t.client.calls.some((call) => call.target.includes('situation=closed'))).toBe(false);
    fireEvent.click(screen.getByTestId('home.org-card.clear'));
    expect(screen.queryByTestId('home.org-card.result')).toBeNull();
  });
});

describe('the card "My tasks" of the start page', () => {
  /** The hub's counters of the organization: 7 tasks, 3 of them the reader's open ones. */
  const counts = (total: number) => ({
    by_status: { todo: 2, inProgress: 1, completed: 4 },
    by_urgency: { low: 0, normal: 6, high: 0, urgent: 1 },
    by_overview: { working: 1, waiting: 2, no_agent: 0 },
    by_situation: { answer: 1, person: 0, merge: 1, decision: 0, stuck: 0, paused: 0, result: 0, todo: 0, working: 1 },
    by_work_state: { merge: 1, waiting: 1, working: 1, noagent: 0, done: 4 },
    done_today: 1,
    total,
  });

  it('lists only the open tasks of the reader with the hub\'s "N open", while the hub can filter them', async () => {
    const t = await world();
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { [START_NET_FREE]: true, [WORK_MANAGEMENT]: true } } as never,
    }));
    const asked: string[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
      asked.push(target);
      return counts(target.includes('mine=1') ? 3 : 7);
    });
    start(t);
    const count = await screen.findByTestId('home.card.mine.count');
    expect(count).toHaveTextContent(/^3 open$/);
    expect(count).toHaveAttribute('data-count', '3');
    // the hub counts and lists the reader's open tasks (`mine=1` with the open statuses): the client adds nothing up
    expect(asked.some((target) => target.includes('mine=1') && target.includes('query='))).toBe(true);
    await waitFor(() =>
      expect(
        t.client.calls.some(
          (call) => call.target.startsWith(`/v1/workgroups/${t.wg}/tasks?`) && /mine=1.*query=/.test(call.target),
        ),
      ).toBe(true),
    );
    expect(screen.getByTestId('home.card.mine.all')).toHaveAttribute('href', `/o/${t.org}/tasks?mine=1&open=1`);
  });

  it("lists every own task with the hub's number while the hub has work management off", async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => counts(5));
    start(t);
    const count = await screen.findByTestId('home.card.mine.count');
    expect(count).toHaveTextContent(/^5$/);
    expect(t.client.calls.some((call) => call.target.includes('mine=1') && call.target.includes('query='))).toBe(false);
    expect(screen.getByTestId('home.card.mine.all')).toHaveAttribute('href', `/o/${t.org}/tasks?mine=1`);
  });
});

describe('the start page of net free as the owner tidied it up (2026-12-15)', () => {
  it('shows the overview of the tasks as the hub counted them, each number a link to its sub-page, and no task', async () => {
    const t = await world();
    start(t);
    const tasks = await screen.findByTestId('home.netfree.tasks');
    expect(tasks).toHaveAccessibleName('All tasks');
    // the organization card of the DFX Work design stands above the situations: its tiles are the five task states
    expect(screen.getByTestId('home.org-card')).toBeInTheDocument();
    // the one figure of the page is net free; the situations stand behind one closed control, the ones that need a
    // person first, each the hub's number of its situation as the link to its sub-page: none is left out
    const shownFigures = screen.getByTestId('home.netfree').querySelectorAll('dl > [data-testid*=".figure."]');
    expect([...shownFigures].map((found) => found.getAttribute('data-testid'))).toEqual([
      'home.netfree.overview.figure.free',
    ]);
    expect(screen.getByTestId('home.netfree.tasks.more')).toHaveAttribute('data-open', 'false');
    fireEvent.click(screen.getByTestId('home.netfree.tasks.more.toggle'));
    const more = within(screen.getByTestId('home.netfree.tasks.more.panel')).getAllByTestId('home.netfree.tasks.link');
    expect(more.map((link) => [link.dataset.tile, link.textContent])).toEqual(
      [...START_TILES, 'result', ...MORE_TILES].map((name) => [name, SHOWN[name]]),
    );
    for (const name of START_TILES)
      expect(more.find((link) => link.dataset.tile === name)).toHaveAttribute(
        'href',
        `/o/${t.org}/situation?show=${name}`,
      );
    // "Needs a decision" counts the hub's subscriptions that need their owner, as the tile of before did; a screen
    // reader hears the situation with its number
    expect(screen.getByRole('link', { name: 'Needs a decision: 6' })).toBeInTheDocument();
    expect(START_MORE).toEqual(['result', ...MORE_TILES]);
    expect(within(screen.getByTestId('home.netfree.tasks.more.panel')).getAllByRole('listitem')[5]).toHaveTextContent(
      /^7Result ready/,
    );
    expect(screen.getByRole('link', { name: 'Result ready: 7' })).toHaveAttribute(
      'href',
      `/o/${t.org}/situation?show=result`,
    );
    // no single task and no list of them: no entry, no list, no person, no composer
    for (const gone of ['attention.item', 'attention.list', 'agents.person', 'home.new', 'attention.compose'])
      expect(screen.queryAllByTestId(gone)).toHaveLength(0);
    expect(screen.getByTestId('home.netfree').querySelectorAll('[data-calm-list]')).toHaveLength(0);
    // a number leads to the sub-page that lists the tasks of its situation
    fireEvent.click(screen.getByRole('link', { name: 'Stuck: 5' }));
    expect(await screen.findByTestId('situation')).toBeInTheDocument();
  });

  it('says "–" and the scope while the counters of the tasks are not there', async () => {
    const t = await world();
    t.client.on(ACROSS, () => {
      throw new HubError('unavailable', 503);
    });
    start(t);
    await screen.findByTestId('home.netfree.overview.figure.free');
    await waitFor(() => expect(t.client.of(ACROSS).length).toBeGreaterThan(0));
    fireEvent.click(screen.getByTestId('home.netfree.tasks.more.toggle'));
    for (const link of screen.getAllByTestId('home.netfree.tasks.link')) {
      expect(link).toHaveTextContent(/^–$/);
      expect(link).toHaveAttribute('data-count', '');
    }
    expect(screen.getByRole('link', { name: 'Waiting for an answer: –' })).toBeInTheDocument();
  });

  it('leaves the milestones "When free again" to "My subscriptions"', async () => {
    const t = await world();
    const { router } = start(t, 'de');
    const chart = await screen.findByTestId('home.netfree.chart');
    await within(chart).findByTestId('uplot');
    // the preview is on, its sentence behind the (i) stays, the milestones do not
    expect(within(chart).getByTestId('subscriptions.preview.switch')).toBeChecked();
    expect(within(chart).getByTestId('subscriptions.preview.note')).toBeInTheDocument();
    expect(screen.queryByTestId('subscriptions.preview.milestones')).toBeNull();
    expect(screen.queryByText(/Wann wieder frei/)).toBeNull();
    await act(() => router.navigate('/subscriptions'));
    expect(await screen.findByTestId('subscriptions.preview.milestones')).toHaveTextContent(
      /^Wann wieder frei – ohne weiteren Verbrauch$/,
    );
  });

  it('names the page in the head of the design and leads to the subscriptions from the card "Model availability"', async () => {
    const t = await world();
    start(t, 'de');
    await screen.findByTestId('home.netfree.overview.figure.free');
    const heading = screen.getByRole('heading', { level: 1 });
    expect(heading).toHaveTextContent(/^Start$/);
    expect(heading).not.toHaveClass('sr-only');
    expect(heading).toBe(screen.getByTestId('home.head.title'));
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    // the prototype's "AI subscriptions" in the card's head, the one link to them (not the sentence of before)
    expect(screen.getByTestId('home.netfree.subscriptions')).toHaveTextContent(/^KI-Abos$/);
    expect(screen.queryByText('Zu deinen KI-Abos')).toBeNull();
    expect(screen.getByTestId('home.netfree').querySelectorAll('a[href="/subscriptions"]')).toHaveLength(1);
  });

  it('keeps the control "Data table" out of sight until it has the focus, and visible on "My subscriptions"', async () => {
    const t = await world();
    const { router } = start(t, 'de');
    const chart = await screen.findByTestId('home.netfree.chart');
    await within(chart).findByTestId('uplot');
    // a screen reader and the Tab key reach it; seen, it takes no space until it has the keyboard focus
    const toggle = within(chart).getByRole('button', { name: 'Datentabelle' });
    // out of sight it is the box of one pixel: its 44 px target and padding only with the focus, else the hidden box
    // would cut its words off sideways (06-web.md section 12.3c C12)
    expect(toggle).toHaveClass('sr-only', 'focus:not-sr-only', 'focus:min-h-11', 'focus:px-2');
    expect(toggle).not.toHaveClass('min-h-11');
    expect(toggle).not.toHaveClass('px-2');
    // opened, the table shows and its control stays in sight, so the mouse closes it again
    fireEvent.click(toggle);
    expect(within(chart).getByTestId('monitoring.chart.table')).toBeInTheDocument();
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(toggle).not.toHaveClass('sr-only');
    expect(toggle).toHaveClass('min-h-11', 'px-2');
    fireEvent.click(toggle);
    expect(within(chart).queryByTestId('monitoring.chart.table')).toBeNull();
    expect(toggle).toHaveClass('sr-only');
    // "My subscriptions" keeps it in sight
    await act(() => router.navigate('/subscriptions'));
    const history = await screen.findByTestId('subscriptions.history');
    const shown = await within(history).findByRole('button', { name: 'Datentabelle' });
    expect(shown).not.toHaveClass('sr-only');
  });

  it('puts the figure beside the range and the preview in one row, closer to the chart', async () => {
    const t = await world();
    const { router } = start(t);
    const free = await screen.findByTestId('home.netfree.overview.figure.free');
    // one wrapping row: the figure, then the range and the preview
    const head = screen.getByTestId('home.netfree.chart.head');
    expect(head).toHaveClass('flex', 'flex-wrap', 'items-center');
    expect(head.firstElementChild).toContainElement(free);
    expect(head).toContainElement(screen.getByTestId('subscriptions.charts.controls'));
    expect(head).toContainElement(screen.getByTestId('subscriptions.preview.switch'));
    // the figure as wide as it is, not a cell of the grid of a summary
    const row = screen.getByTestId('home.netfree.overview.figures');
    expect(row).toHaveClass('flex', 'flex-wrap');
    expect(row).not.toHaveClass('grid');
    // closer rows above the chart; the controls keep their touch target (44 px, 06-web.md section 12.1)
    expect(screen.getByTestId('home.netfree.chart')).toHaveClass('gap-2');
    expect(screen.getByTestId('home.netfree.chart')).not.toHaveClass('gap-4');
    for (const radio of within(head).getAllByRole('radio')) expect(radio).toHaveClass('min-h-11');
    // "My subscriptions" shows its summary in the card "Model availability", side by side as well
    await act(() => router.navigate('/subscriptions'));
    expect(await screen.findByTestId('subscriptions.overview.figures')).toHaveClass('flex');
    expect(screen.getByTestId('subscriptions.charts')).toHaveClass('gap-4');
    expect(screen.queryByTestId('subscriptions.charts.head')).toBeNull();
  });

  it('names the section "Model availability" with or without the devices, never as the title of its chart', async () => {
    const t = await world();
    const locks = prefsCollapseLocks(new Prefs(null), 'user-test');
    const pages = PAGES.map((page) => ({
      ...page,
      element: <CollapseLocksProvider value={locks}>{page.element}</CollapseLocksProvider>,
    }));
    mount(t, pages, `/o/${t.org}`);
    const alone = await screen.findByTestId('home.netfree.availability');
    await screen.findByTestId('home.netfree.chart');
    expect(alone).toHaveAccessibleName('Model availability');
    expect(within(alone).getAllByRole('heading', { level: 2 })[0]).toHaveTextContent(/^Model availability$/);
    // the chart inside keeps its own title, which the card does not repeat
    expect(within(alone).getAllByRole('heading', { name: 'Model availability' })).toHaveLength(1);
    expect(screen.queryByTestId('home.netfree.heading')).toBeNull();
    cleanup();
    // with the device capacity on the start page (ADR-1291): the heading of the subscriptions' part names them
    t.store.update('config', (config) => ({
      ...config,
      config: {
        ...config.config,
        features: { [START_NET_FREE]: true, [DEVICE_CAPACITY_CHARTS]: true, [START_DEVICE_CAPACITY]: true },
      } as never,
    }));
    mount(t, pages, `/o/${t.org}`, 'en', undefined, undefined, { watchMonitoring: () => () => undefined });
    const section = await screen.findByTestId('home.netfree.availability');
    const heading = screen.getByTestId('home.netfree.heading');
    expect(section).toContainElement(heading);
    expect(heading.tagName).toBe('H2');
    expect(heading).toHaveTextContent(/^Model availability$/);
  });

  it('shows "Model availability" as the prototype\'s plain card: no collapse and no lock', async () => {
    const t = await world();
    const storage = new Map<string, string>();
    const locks = prefsCollapseLocks(
      new Prefs({
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => void storage.set(key, value),
        removeItem: (key) => void storage.delete(key),
      }),
      'user-test',
    );
    mount(
      t,
      PAGES.map((page) => ({
        ...page,
        element: <CollapseLocksProvider value={locks}>{page.element}</CollapseLocksProvider>,
      })),
      `/o/${t.org}`,
    );
    const card = await screen.findByTestId('home.netfree.availability');
    await screen.findByTestId('home.netfree.overview.figure.free');
    // a card of the design (radius 12, a 1 px line, the surface), the chart at once, the figure in the row of its
    // controls (owner, 2026-12-15)
    expect(card).toHaveClass('rounded-lg', 'border', 'border-gray-200', 'bg-white');
    expect(within(card).getByTestId('home.netfree.chart')).toBeInTheDocument();
    expect(screen.getByTestId('home.netfree.chart.head')).toContainElement(
      screen.getByTestId('home.netfree.overview.figure.free'),
    );
    // beside the title the time the figures stand for (the prototype's clock): the hub's `at` of the summary, as a
    // time of day
    const at = within(card).getByTestId('home.netfree.availability.at');
    expect(at.tagName).toBe('TIME');
    expect(at).toHaveAttribute('datetime', new Date(NOW).toISOString());
    expect(at).toHaveTextContent(/^\d\d:\d\d$/);
    // "AI subscriptions" in its head; no collapse control and no lock (the prototype's `PROTO.modelAvailability`)
    expect(within(card).getByTestId('home.netfree.subscriptions')).toHaveAttribute('href', '/subscriptions');
    expect(screen.queryByTestId('home.netfree.section')).toBeNull();
    expect(screen.queryByTestId('home.netfree.section.toggle')).toBeNull();
    expect(screen.queryByTestId('home.netfree.section.lock')).toBeNull();
    expect(within(card).queryByRole('button', { name: /Lock/ })).toBeNull();
    expect(locks.pin(orgSection(t.org, 'home.subscriptions'))).toBeNull();
  });
});

describe('the switch of the start page', () => {
  it('shows the situation view of before while the hub has it off, and follows the hub', async () => {
    const t = await world({ on: false });
    start(t);
    expect(await screen.findByTestId('home.screen')).toBeInTheDocument();
    expect(screen.queryByTestId('home.netfree')).toBeNull();
    // the page of before as it was: its overview with the tiles as switches, its heading in sight, its link to "My
    // subscriptions", and none of the start page of net free
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
    // the organization card of the design, then the situations as switches behind "More situations", "Result ready"
    // among them
    expect(screen.getByTestId('home.org-card')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('overview.more.toggle'));
    expect(screen.getByTestId('overview.count.answer').tagName).toBe('BUTTON');
    expect(screen.getByTestId('overview.count.result').tagName).toBe('BUTTON');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Home$/);
    expect(screen.getByRole('heading', { level: 1 })).not.toHaveClass('sr-only');
    expect(screen.getByTestId('home.subscriptions')).toHaveAttribute('href', '/subscriptions');
    expect(screen.queryByTestId('home.netfree.tasks')).toBeNull();
    act(() => switchTo(t, true));
    expect(await screen.findByTestId('home.netfree')).toBeInTheDocument();
    expect(screen.queryByTestId('home.screen')).toBeNull();
  });
});
