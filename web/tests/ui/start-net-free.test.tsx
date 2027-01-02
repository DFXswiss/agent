// U-WEB-ui-start-net-free (06-web.md section 4.0, ADR-1189): the start page `/o/:org` while the hub has the switch
// `start_net_free` on – the prototype's Home (owner, 2026-12-17) as an overview without a single entry (ADR-3861): the
// head, the one period of the page, the tile of the deploy requests, the organization card, the reader's own numbers,
// the compact card "Model availability" (the workspace's share with its bar, the usable ones, and the two charts of "My
// subscriptions" one below the other: the course of net free and the token use per hour) from the hub answers "My
// subscriptions" reads, the one link to the situations ("Situations"), then the devices' part; a user without a subscription, a failed read with "Reload", the loading state and a locked session
// as on "My subscriptions"; off, the route shows the situation view of before. The tests set the switch themselves
// (never the shipped value). uPlot is replaced here as in `subscription-history.test.tsx`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { Prefs } from '../../src/core/account/prefs';
import { orgSection, prefsCollapseLocks } from '../../src/core/calm/collapse';
import { CollapseLocksProvider } from '../../src/ui/calm/collapse';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { pairKey } from '../../src/core/log/state';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { setLog, setPlatform } from '../../src/core/store/slices/orgs';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { HOUR_MS } from '../../src/core/subscriptions/hours';
import { KIND } from '../../src/core/credentials/subscriptions';
import { START_DEVICE_CAPACITY } from '../../src/core/monitoring/start-switch';
import { DEVICE_CAPACITY_CHARTS, START_NET_FREE, WORK_MANAGEMENT, WORKSPACE_USAGE } from '../../src/core/work/features';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { quotaName, RENEW_MS } from '../../src/ui/subscriptions/GitHubQuotaChart';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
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
  default: (props: {
    title: string;
    labels: readonly string[];
    axis?: { span: readonly [number, number] };
    data: { series: readonly { values: readonly (number | null)[] }[] };
    palette?: readonly unknown[];
  }) => (
    <p
      data-testid="uplot"
      data-axis={props.axis?.span.join(' ')}
      data-newest={props.data.series.map((series) => series.values.at(-1)).join(' ')}
      data-palette={props.palette?.length}
    >{`${props.title}: ${props.labels.join(', ')}`}</p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const SUB = '0190f000-0000-7000-8000-000000000601';
const LIST = 'GET /v1/me/subscriptions';
const HOURS = 'GET /v1/me/subscriptions/usage/hours';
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
  open_pull: 0,
  open_result: 7,
  open_todo: 8,
  open_total: 45,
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
 *  and left out of the headline as `failed`, but counted in "DFX Workspace". */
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
 *  the two that ask, as the hub gives them - no figure, every part left out as `failed`, so "DFX Workspace" has no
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
  return { ...found, general: general && found.general, fable: fable && found.fable };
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
    org_subscription_requests: 0,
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
  // no open step waits (ADR-2911)
  t.client.on('GET /v1/me/open-steps', () => ({ items: [], next_before: null, total: 0 }));
  // no deploy request waits for the reader (ADR-849 section 7)
  t.client.on(`GET /v1/orgs/${t.org}/deploy-attention`, () => ({ items: [], next_before: null, total: 0 }));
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
  t.client.on(HOURS, (_body, target) => hoursOf(target, 1250));
  across(t, ASKING.length);
  await assertServedPair(t.client);
  return t;
}

/** The hub's token use per hour of the span asked for: `tokens` in its newest hour, on the one line of the course; none
 *  without use. */
const hoursOf = (target: string, tokens: number, category = 'workspace') => {
  const query = new URLSearchParams(target.split('?')[1]);
  const [since, until] = [Date.parse(query.get('since')!), Date.parse(query.get('until')!)];
  const count = Math.ceil((until - since) / HOUR_MS);
  const values = Array.from({ length: count }, (_, index) => (index === count - 1 ? tokens : 0));
  return {
    since: iso(since),
    until: iso(until),
    minute: Number(query.get('minute')),
    hours: values.map((value, index) => ({ start: iso(since + index * HOUR_MS), tokens: value })),
    lines: tokens === 0 ? [] : [{ category, provider: 'claude', tokens: values }],
  };
};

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
  { path: '/o/:org/tasks/all', element: <p data-testid="tasks">tasks</p> },
  { path: '/o/:org/w/:wg', element: <p data-testid="workgroup">workgroup</p> },
];

const start = (t: CredWorld, locale: 'en' | 'de' = 'en') => mount(t, PAGES, `/o/${t.org}`, locale);

beforeEach(async () => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
  await preloadScreens();
});
afterEach(() => vi.useRealTimers());

describe('the start page of net free', () => {
  it('shows "Model availability" as the prototype\'s compact card from the hub answer of "My subscriptions", in German', async () => {
    const t = await world();
    const { router } = start(t, 'de');
    const page = await screen.findByTestId('home.netfree');
    const card = await screen.findByTestId('home.availability');
    // the compact workspace figure: the hub's headline in bold with its share bar, the usable ones of the counted ones
    const free = await within(card).findByTestId('home.availability.free');
    expect(free).toHaveTextContent(/^8,1\s%\sfrei$/);
    expect(within(card).getByTestId('home.availability.usable')).toHaveTextContent(/^1 von 3 Abos nutzbar$/);
    // and the two charts of "My subscriptions" (ADR-1189 §11), first the last 24 hours: the hub's course of the
    // range `24h` and its token use per hour
    const charts = within(card).getByTestId('home.availability.charts');
    expect(charts).toHaveAccessibleName('Netto frei im Verlauf und Tokenverbrauch pro Stunde');
    await waitFor(() => expect(within(charts).getAllByTestId('uplot')).toHaveLength(2));
    expect(
      within(charts)
        .getAllByTestId('uplot')
        .map((chart) => chart.textContent),
    ).toEqual(['Netto frei im Verlauf: DFX Workspace · Claude', 'Tokenverbrauch pro Stunde: DFX Workspace · Claude']);
    expect(t.client.of(SUMMARY).some((call) => call.target.includes('step=300'))).toBe(true);
    // the general variant, no switch "Fable", no list, no composer
    expect(screen.queryByTestId('subscriptions.fable')).toBeNull();
    expect(screen.queryByTestId('subscriptions.rows')).toBeNull();
    for (const gone of ['overview', 'attention.compose', 'agents.switch', 'home.subscriptions'])
      expect(screen.queryByTestId(gone)).toBeNull();
    // every link of the page, in its order: "Capture task" and "New task with agent" of the head, the tile of the
    // deploy requests first, the members and the five states of the organization card, the reader's own numbers, the
    // subscriptions of the card "Model availability" and "Situations" - and none to a single task or request
    expect([...page.querySelectorAll('a')].map((link) => link.getAttribute('href')!)).toEqual([
      `/o/${t.org}/tasks?capture=1`,
      `/o/${t.org}?new=1`,
      `/o/${t.org}/deploys`,
      `/o/${t.org}/members`,
      // each of this organization alone, as its number counts it
      `/o/${t.org}/tasks/all?org=${t.org}&work_state=merge`,
      `/o/${t.org}/tasks/all?org=${t.org}&work_state=waiting`,
      `/o/${t.org}/tasks/all?org=${t.org}&work_state=working`,
      `/o/${t.org}/tasks/all?org=${t.org}&work_state=noagent`,
      `/o/${t.org}/tasks/all?org=${t.org}&done_today=1`,
      // the line below the tiles: what goes on by itself and what is not known
      `/o/${t.org}/tasks/all?org=${t.org}&work_state=pending`,
      `/o/${t.org}/tasks/all?org=${t.org}&work_state=unknown`,
      `/o/${t.org}/situation?show=steps`,
      // "Waiting for you": the reader's tasks that wait or wait for the merge
      `/o/${t.org}/tasks?org=${t.org}&mine=1&overview=waiting`,
      `/o/${t.org}/tasks?org=${t.org}&mine=1`,
      // "AI subscriptions" in the head of the card "Model availability" (the prototype's Home)
      '/subscriptions',
      // the one way to the situations, at their sub-page
      `/o/${t.org}/situation`,
    ]);
    // "My subscriptions" shows the same share of the same answer
    await act(() => router.navigate('/subscriptions'));
    expect(await screen.findByTestId('subscriptions.overview.figure.free')).toHaveTextContent(/8,1\s%/);
    // the reads: those of "My subscriptions", the counters of the situation view of before and the hub's counters of
    // the organization card and the reader's own tasks, and the reader's open deploy requests (ADR-849 section 7), no
    // other route of the organization (the reader's open steps are `/v1/me/open-steps`, ADR-2911): the page reads no
    // list of tasks, and of the requests and the steps the smallest page, which names their number
    const reads = t.client.calls.map((call) => call.target.split('?')[0]!);
    const counts = `/v1/orgs/${t.org}/tasks/counts`;
    const deploys = `/v1/orgs/${t.org}/deploy-attention`;
    expect(reads.filter((read) => read.startsWith('/v1/orgs/') || read.includes('/attention'))).toEqual(
      reads.filter((read) => read === ACROSS_PATH || read === counts || read === deploys),
    );
    expect(reads).toContain(ACROSS_PATH);
    expect(reads).toContain(counts);
    expect(reads.filter((read) => read.endsWith('/tasks'))).toEqual([]);
    // no title of a task either (they are events of a workgroup): the one read of events is that of the names
    expect(new Set(reads.filter((read) => read.endsWith('/events')))).toEqual(new Set([`/v1/scopes/${t.org}/events`]));
    for (const path of [deploys, '/v1/me/open-steps']) {
      const pages = t.client.calls.filter((call) => call.target.split('?')[0] === path);
      const limits = pages.map((call) => new URLSearchParams(call.target.split('?')[1]).get('limit'));
      expect(new Set(limits), path).toEqual(new Set(['1']));
    }
  });

  it('names the course incomplete until its last page is read (SUB-COURSE-PAGED)', async () => {
    const t = await world();
    const served = t.client.routes.get(SUMMARY)!;
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    t.client.on(SUMMARY, async (body, target) => {
      const last = new URLSearchParams(target.split('?')[1]).has('cursor');
      if (last) await held;
      const found = (await served(body, target)) as Record<string, unknown>;
      const next = last ? null : 'Qm9vdGgtY3Vyc29yLXRlc3.1';
      return { ...found, history_page: { next, counted: last ? 1 : 0, total: 1, restarted: false } };
    });
    start(t);
    const card = await screen.findByTestId('home.availability');
    await waitFor(() => expect(t.client.of(SUMMARY).some((call) => call.target.includes('cursor='))).toBe(true));
    expect(await within(card).findByTestId('subscriptions.history.incomplete')).toBeInTheDocument();
    await act(async () => release());
    await waitFor(() => expect(within(card).queryByTestId('subscriptions.history.incomplete')).toBeNull());
    expect(within(card).getByTestId('subscriptions.history')).toHaveAttribute('data-complete', 'true');
  });

  it('names the course the hub still prepares, as "My subscriptions" does (SUB-COURSE-PREPARED)', async () => {
    const t = await world();
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body, target) => {
      const found = (await served(body, target)) as Record<string, unknown>;
      return { ...found, history_page: { next: null, counted: 1, total: 1, restarted: false, prepared: false } };
    });
    start(t);
    const card = await screen.findByTestId('home.availability');
    expect(await within(card).findByTestId('subscriptions.history.incomplete')).toHaveTextContent(
      'The course is still being prepared: some of its values may be missing.',
    );
    expect(within(card).getByTestId('subscriptions.history')).toHaveAttribute('data-complete', 'false');
  });

  it('says that no workspace quota is read yet without a headline of DFX Workspace', async () => {
    const t = await world({ headline: false });
    start(t);
    expect(await screen.findByTestId('home.availability.none')).toHaveTextContent(
      /^No workspace quota readings yet\.$/,
    );
    expect(screen.queryByTestId('home.availability.free')).toBeNull();
  });

  it('says with nothing left when the next subscription frees up, and turns the figure red', async () => {
    const t = await world();
    // the 5 hours of the measured subscription used up until `RESET`
    const rows = [
      account(SUB, {
        measured_at: iso(READ_AT),
        state: 'exhausted',
        release: iso(RESET),
        figure: figure(0, false, RESET),
        factors: [factor('five_hour', 100, RESET, 0)],
      }),
      ...ASKING_ROWS,
    ];
    const spent = (target: string) =>
      summaryOf(target, () => variant(NOW, rows, { ahead: ahead(target, null, rows), history: course(target, 0) }));
    const state = { usable: false, binding: 'five_hour', release: iso(RESET) };
    const served = t.client.routes.get(LIST)!;
    t.client.on(LIST, async (body, target) => {
      const { subscriptions } = (await served(body, target)) as { subscriptions: { id: string }[] };
      const reading = listedReading(spent(SUMMARY), SUB);
      return {
        subscriptions: subscriptions.map((item) =>
          item.id === SUB ? { ...item, reading, state, fable_state: state } : item,
        ),
      };
    });
    t.client.on(SUMMARY, (_body, target) => spent(target));
    await assertServedPair(t.client);
    start(t);
    // the warning is the red figure: the bar is empty
    const now = await screen.findByTestId('home.availability.free');
    expect(now).toHaveTextContent('0% free');
    expect(now).toHaveClass('text-red-800');
    expect(screen.getByTestId('home.availability.usable')).toHaveTextContent(/^0 of 3 subscriptions usable$/);
    expect(screen.getByTestId('home.availability.release')).toHaveTextContent(/^Frees up .*\d\d:\d\d$/);
    const bar = screen.getByTestId('home.availability.summary').querySelector('[aria-hidden="true"] > span');
    expect(bar).toHaveStyle({ width: '0%' });
  });

  it('shows a user without a subscription the empty text of "My subscriptions" and the token use per hour alone', async () => {
    const t = await world();
    t.client.on(HOURS, (_body, target) => hoursOf(target, 9, 'other'));
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, (_body, target) => summaryOf(target, () => none(target), []));
    // without a subscription none asks its owner, in the tile neither
    across(t, 0);
    await assertServedPair(t.client);
    start(t);
    expect(await screen.findByTestId('home.availability.empty')).toHaveTextContent(
      'No subscription yet. Add one and the platform logs it in and measures it for you.',
    );
    expect(screen.queryByTestId('home.availability.summary')).toBeNull();
    // no course of net free, the token use of other people's subscriptions in the one period of the page, named by the
    // (i) as the person's own use
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
    const charts = screen.getByTestId('home.availability.charts');
    expect(charts).toHaveAccessibleName('Token use per hour');
    expect(await within(charts).findByTestId('uplot')).toHaveTextContent(
      'Token use per hour: Other subscriptions (your use) · Claude',
    );
    expect(within(charts).queryByRole('radiogroup')).toBeNull();
    fireEvent.click(within(charts).getByTestId('subscriptions.hours.note'));
    expect(await screen.findByText(/your own use of other people's subscriptions/)).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('home.period.7d'));
    await waitFor(() => expect(within(charts).getByTestId('subscriptions.hours')).toHaveAttribute('data-range', '7d'));
    // the card keeps its head with the way to the subscriptions
    expect(screen.getByTestId('home.availability.subscriptions')).toHaveAttribute('href', '/subscriptions');
  });

  it('says that the subscriptions are read, then a failed read with its reason and "Reload"', async () => {
    const t = await world();
    let fail = true;
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body, target) => {
      await held;
      // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
      if (fail) throw new HubError('unavailable', 200);
      return served(body, target);
    });
    start(t);
    expect(await screen.findByTestId('subscriptions.loading')).toHaveTextContent('Loading the subscriptions…');
    expect(screen.queryByTestId('home.availability.summary')).toBeNull();
    await act(async () => release());
    const failed = await screen.findByTestId('subscriptions.load-failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('home.availability.summary')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('subscriptions.reload'));
    expect(await screen.findByTestId('home.availability.free')).toHaveTextContent('8.1% free');
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
  });

  it('says the loading and the failed read in German, with the texts of "Meine Abos"', async () => {
    const t = await world();
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    t.client.on(SUMMARY, async () => {
      await held;
      // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
      throw new HubError('unavailable', 200);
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
    expect(await screen.findByTestId('home.availability.free')).toHaveTextContent('8.1% free');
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
  it("leads from a tile with the hub's number to the list of exactly the tasks it counts, and lists none itself", async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
      by_status: { todo: 12, inProgress: 0, completed: 1200 },
      by_urgency: { low: 0, normal: 1212, high: 0, urgent: 0 },
      by_overview: { working: 0, waiting: 12, no_agent: 0 },
      by_situation: {
        answer: 12,
        person: 0,
        merge: 0,
        decision: 0,
        stuck: 0,
        paused: 0,
        pull: 0,
        result: 0,
        todo: 0,
        working: 0,
      },
      by_work_state: { merge: 10, waiting: 12, working: 0, noagent: 0, done: 1200 },
      done_today: 1100,
      total: 1212,
    }));
    const { router } = start(t);
    const tile = await screen.findByTestId('home.org-card.tile.waiting');
    await waitFor(() => expect(tile).toHaveAttribute('data-count', '12'));
    expect(tile).toHaveAccessibleName('Waiting 12');
    expect(tile).toHaveAttribute('href', `/o/${t.org}/tasks/all?org=${t.org}&work_state=waiting`);
    // "Finished today" is a filter of its own on the Tasks page: the tasks `done_today` counts, not all finished ones
    const done = screen.getByTestId('home.org-card.tile.done');
    expect(done).toHaveTextContent(/1,100$/);
    expect(done).toHaveAttribute('href', `/o/${t.org}/tasks/all?org=${t.org}&done_today=1`);
    // a state without a task keeps its tile and its link
    expect(screen.getByTestId('home.org-card.tile.working')).toHaveTextContent(/0$/);
    // "Members" of the card: the outlined small button of a card's head
    expect(screen.getByTestId('home.org-card.members')).toHaveClass('border', 'border-gray-300', 'rounded', 'px-3');
    fireEvent.click(tile);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/tasks/all`));
    expect(router.state.location.search).toBe(`?org=${t.org}&work_state=waiting`);
    // no list of tasks was read for it, of the organization or of a workgroup
    expect(t.client.calls.some((call) => /^\/v1\/(orgs|workgroups)\/[^/]+\/tasks\?/.test(call.target))).toBe(false);
  });
});

describe("the reader's own numbers on the start page", () => {
  /** The hub's counters of the organization: 7 tasks, 3 of them the reader's open ones. */
  const counts = (total: number) => ({
    by_status: { todo: 2, inProgress: 1, completed: 4 },
    by_urgency: { low: 0, normal: 6, high: 0, urgent: 1 },
    by_overview: { working: 1, waiting: 2, no_agent: 0 },
    by_situation: {
      answer: 1,
      person: 0,
      merge: 1,
      decision: 0,
      stuck: 0,
      paused: 0,
      pull: 0,
      result: 0,
      todo: 0,
      working: 1,
    },
    by_work_state: { merge: 1, waiting: 1, working: 1, noagent: 0, done: 4 },
    done_today: 1,
    total,
  });

  it('counts only the open tasks of the reader while the hub can filter them', async () => {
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
    const tile = await screen.findByTestId('home.card.mine');
    await waitFor(() => expect(tile).toHaveAttribute('data-count', '3'));
    expect(tile).toHaveAccessibleName('My open tasks 3');
    // the hub counts the reader's open tasks (`mine=1` with the open statuses): the client adds nothing up
    expect(asked.some((target) => target.includes('mine=1') && target.includes('query='))).toBe(true);
    expect(tile).toHaveAttribute('href', `/o/${t.org}/tasks?org=${t.org}&mine=1&open=1`);
  });

  it('counts in "Waiting for you" the reader\'s tasks that wait or wait for the merge', async () => {
    const t = await world();
    const asked: string[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
      asked.push(target);
      return counts(target.includes('overview=waiting') ? 2 : 7);
    });
    start(t);
    const tile = await screen.findByTestId('home.card.waiting');
    // the hub's number of exactly the tasks the link lists: "My tasks" under the overview `waiting` (the states
    // "Waiting" and "Waiting for merge"), not the attention list of the records waiting for the reader by name
    await waitFor(() => expect(tile).toHaveAccessibleName('Waiting for you 2'));
    expect(asked.some((target) => target.includes('mine=1') && target.includes('overview=waiting'))).toBe(true);
    expect(t.client.calls.some((call) => call.target.startsWith(`/v1/orgs/${t.org}/attention?`))).toBe(false);
    expect(tile).toHaveAttribute('href', `/o/${t.org}/tasks?org=${t.org}&mine=1&overview=waiting`);
    // the three tiles are one named group, in the order of who must act first
    const tiles = within(screen.getByRole('group', { name: 'Your tasks' })).getAllByRole('link');
    expect(tiles.map((link) => link.dataset.testid)).toEqual(['home.steps', 'home.card.waiting', 'home.card.mine']);
  });

  it("counts every own task with the hub's number while the hub has work management off", async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => counts(5));
    start(t, 'de');
    const tile = await screen.findByTestId('home.card.mine');
    await waitFor(() => expect(tile).toHaveAccessibleName('Meine Tasks 5'));
    expect(t.client.calls.some((call) => call.target.includes('mine=1') && call.target.includes('query='))).toBe(false);
    expect(tile).toHaveAttribute('href', `/o/${t.org}/tasks?org=${t.org}&mine=1`);
  });

  it('says below the five task states that their numbers could not be read when that read alone fails', async () => {
    const t = await world();
    const path = `/v1/orgs/${t.org}/tasks/counts`;
    t.client.on(`GET ${path}`, (_body, target) => {
      // the card's counters are the ones without a filter
      if (target === path) throw new HubError('unavailable', 200);
      return counts(5);
    });
    start(t);
    const card = await screen.findByTestId('home.org-card');
    const failed = await within(card).findByTestId('home.org-card.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveTextContent(/^The counts could not be loaded\.$/);
    for (const tile of within(card).getAllByTestId(/^home\.org-card\.tile\.[a-z]+$/)) {
      expect(tile).toHaveTextContent(/–$/);
      expect(tile).toHaveAttribute('data-count', '');
    }
    // the reader's own numbers are there, with no word of a failure
    for (const own of ['waiting', 'mine'])
      await waitFor(() => expect(screen.getByTestId(`home.card.${own}`)).toHaveAttribute('data-count', '5'));
    expect(screen.queryByTestId('home.work.failed')).toBeNull();
  });

  it.each(['overview=waiting', 'mine=1&'])(
    'says once that the numbers could not be read when the read of one fails (%s)',
    async (failing) => {
      const t = await world();
      t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
        // an answer the page cannot use: a failure, never a zero
        const waiting = target.includes('overview=waiting');
        if (target.includes('mine=1') && waiting === (failing === 'overview=waiting')) {
          throw new HubError('unavailable', 200);
        }
        return counts(5);
      });
      start(t);
      expect(await screen.findByTestId('home.work.failed')).toHaveAttribute('role', 'alert');
      expect(screen.queryByTestId('home.org-card.failed')).toBeNull();
      const [bad, good] = failing === 'overview=waiting' ? ['waiting', 'mine'] : ['mine', 'waiting'];
      expect(screen.getByTestId(`home.card.${bad}`)).toHaveTextContent(/–$/);
      expect(screen.getByTestId(`home.card.${bad}`)).toHaveAttribute('data-count', '');
      await waitFor(() => expect(screen.getByTestId(`home.card.${good}`)).toHaveAttribute('data-count', '5'));
    },
  );

  // KEPT-COUNTS: while the hub counts the tasks again it answers `counting` and no figure; neither a failure nor zero.
  // The counters ask again after `COUNTING_RETRY_MS` (5 s), on real timers here, as the page's other timers run.
  /** Every alert of the page. */
  const alerts = () => screen.queryAllByRole('alert').map((node) => `${node.dataset.testid}: ${node.textContent}`);
  it('says in "Waiting for you" and "My tasks" that the tasks are being counted, no figure, then its figures', async () => {
    const t = await world();
    let counting = true;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) =>
      counting ? { counting: { reason: 'building' } } : counts(target.includes('overview=waiting') ? 2 : 5),
    );
    start(t);
    const waiting = await screen.findByTestId('home.card.waiting');
    const mine = screen.getByTestId('home.card.mine');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(0));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    // both tiles a dash, still the way to their tasks, and one note that the tasks are being counted (`CountingNote`),
    // no failure anywhere on the page
    for (const tile of [waiting, mine]) {
      expect(tile).toHaveTextContent(/–$/);
      expect(tile).toHaveAttribute('data-count', '');
      expect(tile).toHaveAttribute('href');
    }
    const note = screen.getByTestId('home.work.counting');
    expect(note).toHaveAttribute('role', 'status');
    expect(note).toHaveTextContent(/^The tasks are being counted\. The figures appear shortly\.$/);
    expect(screen.queryByTestId('home.work.failed')).toBeNull();
    expect(alerts()).toEqual([]);
    const before = t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length;
    counting = false;
    await waitFor(() => expect(waiting).toHaveAttribute('data-count', '2'), { timeout: 8_000 });
    await waitFor(() => expect(mine).toHaveAttribute('data-count', '5'));
    expect(screen.queryByTestId('home.work.counting')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(before);
    expect(alerts()).toEqual([]);
  }, 15_000);

  it('shows dashes on the tiles of the organization card and says the tasks are being counted, then its figures', async () => {
    const t = await world();
    let counting = true;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () =>
      counting ? { counting: { reason: 'marked' } } : counts(7),
    );
    start(t);
    const card = await screen.findByTestId('home.org-card');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(0));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    // every tile a dash without a number, the tiles still links, and the card says that the tasks are being
    // counted (the one note of the counters, `CountingNote`); no failure
    const tiles = within(card).getAllByTestId(/^home\.org-card\.tile\.[a-z]+$/);
    expect(tiles).toHaveLength(5);
    for (const tile of tiles) {
      expect(tile).toHaveAttribute('data-count', '');
      expect(tile).toHaveTextContent(/–$/);
    }
    const note = within(card).getByTestId('home.org-card.counting');
    expect(note).toHaveAttribute('role', 'status');
    expect(note).toHaveTextContent(/^The tasks are being counted\. The figures appear shortly\.$/);
    expect(screen.queryByTestId('home.org-card.failed')).toBeNull();
    expect(alerts()).toEqual([]);
    const before = t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length;
    counting = false;
    await waitFor(
      () => expect(within(card).getByTestId('home.org-card.tile.done')).toHaveAttribute('data-count', '1'),
      {
        timeout: 8_000,
      },
    );
    expect(
      ['merge', 'waiting', 'working', 'noagent'].map(
        (name) => within(card).getByTestId(`home.org-card.tile.${name}`).dataset.count,
      ),
    ).toEqual(['1', '1', '1', '0']);
    expect(within(card).queryByTestId('home.org-card.counting')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(before);
    expect(alerts()).toEqual([]);
  }, 15_000);
});

describe('the start page of net free as the owner tidied it up (2026-12-15)', () => {
  it('opens with the period, the deploy requests and the five task states, and leads to the situations once, showing none', async () => {
    const t = await world();
    start(t);
    const card = await screen.findByTestId('home.org-card');
    // the summary of the page (C14: at most six figures): the tile of the deploy requests, always the first one, and
    // the five task states of the organization card, directly after the head; no situation on the page (rule E-61: the
    // situations have their sub-page). The period stands in the header (ADR-4707, `shell/page-tools.test.tsx`);
    // rendered without the shell, as here, it stays in place
    expect(within(card).getAllByTestId(/^home\.org-card\.tile\.[a-z]+$/)).toHaveLength(5);
    const filters = screen.getByTestId('home.head').nextElementSibling!;
    expect(filters).toBe(screen.getByTestId('home.filters'));
    expect(filters.nextElementSibling).toContainElement(screen.getByTestId('home.deploys'));
    expect(filters.nextElementSibling!.nextElementSibling).toBe(card);
    // with no request waiting the tile stands with the hub's 0
    await waitFor(() => expect(screen.getByTestId('home.deploys')).toHaveAttribute('data-count', '0'));
    expect(screen.getByTestId('home.netfree').querySelectorAll('dl > [data-testid*=".figure."]')).toHaveLength(0);
    for (const gone of ['overview', 'home.netfree.tasks', 'attention.item', 'attention.list', 'agents.person'])
      expect(screen.queryAllByTestId(gone)).toHaveLength(0);
    for (const gone of ['home.new', 'attention.compose']) expect(screen.queryAllByTestId(gone)).toHaveLength(0);
    // "Situations": the one quiet link to them, after the cards
    const situations = screen.getByTestId('home.situations');
    expect(situations).toHaveTextContent(/^Situations$/);
    expect(situations).toHaveAttribute('href', `/o/${t.org}/situation`);
    expect(screen.getAllByTestId('home.situations')).toHaveLength(1);
    expect(
      screen.getByTestId('home.card.mine').compareDocumentPosition(situations) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    fireEvent.click(situations);
    expect(await screen.findByTestId('situation')).toBeInTheDocument();
  });

  it('shows the charts in their compact form: no milestones, the data tables out of sight until focused', async () => {
    const t = await world();
    const { router } = start(t, 'de');
    const charts = await screen.findByTestId('home.availability.charts');
    await within(charts).findByTestId('subscriptions.hours.note');
    expect(screen.queryByTestId('subscriptions.preview.milestones')).toBeNull();
    // of both charts: reached by a screen reader and the Tab key, seen they take no space
    const tables = within(charts).getAllByRole('button', { name: 'Datentabelle' });
    expect(tables).toHaveLength(2);
    for (const table of tables) expect(table).toHaveClass('sr-only');
    await act(() => router.navigate('/subscriptions'));
    expect(await screen.findByTestId('subscriptions.preview.milestones')).toHaveTextContent(
      /^Wann wieder frei – ohne weiteren Verbrauch$/,
    );
  });

  it('names the page in the head of the design and leads to the subscriptions from the card "Model availability"', async () => {
    const t = await world();
    start(t, 'de');
    await screen.findByTestId('home.availability.free');
    const heading = screen.getByRole('heading', { level: 1 });
    expect(heading).toHaveTextContent(/^Start$/);
    expect(heading).not.toHaveClass('sr-only');
    expect(heading).toBe(screen.getByTestId('home.head.title'));
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    // the prototype's "AI subscriptions" in the card's head, the one link to them (not the sentence of before)
    expect(screen.getByTestId('home.availability.subscriptions')).toHaveTextContent(/^KI-Abos$/);
    expect(screen.queryByText('Zu deinen KI-Abos')).toBeNull();
    expect(screen.getByTestId('home.netfree').querySelectorAll('a[href="/subscriptions"]')).toHaveLength(1);
  });

  it("puts the devices' part below the prototype's cards while the hub shows it", async () => {
    const t = await world();
    t.store.update('config', (config) => ({
      ...config,
      config: {
        ...config.config,
        features: { [START_NET_FREE]: true, [DEVICE_CAPACITY_CHARTS]: true, [START_DEVICE_CAPACITY]: true },
      } as never,
    }));
    mount(t, PAGES, `/o/${t.org}`, 'en', undefined, undefined, { watchMonitoring: () => () => undefined });
    const devices = await screen.findByTestId('home.devices');
    const card = screen.getByTestId('home.availability');
    expect(card).toHaveAccessibleName('Model availability');
    // the numbers first, then the charts: deploy requests, organization, the reader's own ones, model availability, the
    // devices
    const order = [
      'home.filters',
      'home.deploys',
      'home.org-card',
      'home.steps',
      'home.card.waiting',
      'home.card.mine',
      'home.availability',
      'home.links',
      'home.devices',
    ].map((id) => screen.getByTestId(id));
    for (const [before, after] of order.slice(1).map((node, index) => [order[index]!, node] as const))
      expect(before.compareDocumentPosition(after) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(card).not.toContainElement(devices);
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
    const card = await screen.findByTestId('home.availability');
    await screen.findByTestId('home.availability.free');
    // a card of the design (radius 12, a 1 px line, the surface): the summary row, then the charts
    expect(card).toHaveClass('rounded-lg', 'border', 'border-gray-200', 'bg-white');
    const summary = within(card).getByTestId('home.availability.summary');
    expect(summary).toContainElement(screen.getByTestId('home.availability.free'));
    expect(
      summary.compareDocumentPosition(within(card).getByTestId('home.availability.charts')) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // the share bar: the free part of the track as wide as the hub's headline
    expect(summary.querySelector('[aria-hidden="true"] > span')).toHaveStyle({ width: '8.1%' });
    // beside the title the time the figures stand for (the prototype's clock): the hub's `at` of the summary, as a
    // time of day
    const at = within(card).getByTestId('home.availability.at');
    expect(at.tagName).toBe('TIME');
    expect(at).toHaveAttribute('datetime', new Date(NOW).toISOString());
    expect(at).toHaveTextContent(/^\d\d:\d\d$/);
    // "AI subscriptions" in its head; no collapse control and no lock (the prototype's `PROTO.modelAvailability`)
    expect(within(card).getByTestId('home.availability.subscriptions')).toHaveAttribute('href', '/subscriptions');
    expect(screen.queryByTestId('home.netfree.section')).toBeNull();
    expect(screen.queryByTestId('home.netfree.section.toggle')).toBeNull();
    expect(screen.queryByTestId('home.netfree.section.lock')).toBeNull();
    expect(within(card).queryByRole('button', { name: /Lock/ })).toBeNull();
    expect(locks.pin(orgSection(t.org, 'home.subscriptions'))).toBeNull();
  });
});

/** A viewport `width` pixels wide, as the media queries of the page read it (`useWide`). */
const viewport = (width: number) =>
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: width >= Number(/min-width: (\d+)px/.exec(query)?.[1] ?? Infinity),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));

describe('the two charts of the subscriptions (ADR-1189 §11)', () => {
  const PLACES = [
    { page: 'the start page', path: (t: CredWorld) => `/o/${t.org}`, charts: 'home.availability.charts' },
    { page: '"My subscriptions"', path: () => '/subscriptions', charts: 'subscriptions.charts' },
  ];
  const WIDTHS = [
    { size: 'a phone', width: 390, drawn: 'monitoring.chart.sparkline' },
    { size: 'a tablet', width: 820, drawn: 'monitoring.chart.sparkline' },
    { size: 'a desktop', width: 1440, drawn: 'uplot' },
  ];
  afterEach(() => vi.unstubAllGlobals());

  it.each(PLACES.flatMap((place) => WIDTHS.map((width) => ({ ...place, ...width }))))(
    'stand one below the other over the full width on $page on $size',
    async ({ path, charts: testId, width, drawn }) => {
      viewport(width);
      const t = await world();
      mount(t, PAGES, path(t));
      const charts = await screen.findByTestId(testId);
      await waitFor(() => expect(within(charts).getAllByTestId(drawn)).toHaveLength(2));
      // one column whose children are the one row of controls, the course of net free and the token use per hour: no
      // grid, no row and no breakpoint that sets the charts beside each other (measured in the browser specs)
      expect([...charts.children].map((child) => (child as HTMLElement).dataset.testid)).toEqual([
        'subscriptions.charts.controls',
        'subscriptions.history',
        'subscriptions.hours',
      ]);
      expect(charts).toHaveClass('flex', 'flex-col', 'min-w-0');
      const [, history, hours] = [...charts.children];
      for (const node of [charts, history!, hours!])
        expect(node.className).not.toMatch(/grid|flex-row|(^| )(sm|md|lg|xl):|(^| )(max-)?w-/);
      if (drawn === 'uplot') return;
      // below 861 px the drawing itself spans the content width, with "now" at the same place of both
      const drawings = within(charts).getAllByRole('img');
      expect(drawings).toHaveLength(2);
      for (const drawing of drawings) expect(drawing).toHaveClass('block', 'w-full');
      const now = drawings.map((drawing) => drawing.querySelector('[data-part="now"]')?.getAttribute('x1'));
      expect(now).toEqual(['600', '600']);
    },
  );

  it.each(PLACES)(
    'keep one time axis below 861 px on $page with the preview switched off',
    async ({ path, charts }) => {
      viewport(390);
      const t = await world();
      mount(t, PAGES, path(t));
      const section = await screen.findByTestId(charts);
      await waitFor(() => expect(within(section).getAllByTestId('monitoring.chart.sparkline')).toHaveLength(2));
      fireEvent.click(within(section).getByTestId('subscriptions.preview.switch'));
      const drawings = () => within(section).getAllByRole('img');
      await waitFor(() => expect(section.querySelector('[data-part="now"]')).toBeNull());
      const [course, hours] = drawings();
      // 24 hours in 288 steps of 5 minutes: the axis ends with the last step, so the newest two points of the course
      // stand two steps and one step before the right edge; the newest full hour ends at the time of the newest point,
      // so its bar ends at the same place
      const xs = [
        ...course!
          .querySelector('path')!
          .getAttribute('d')!
          .matchAll(/[ML]([\d.]+) /g),
      ].map(([, x]) => x);
      expect(xs).toEqual([(1200 * 286) / 288, (1200 * 287) / 288].map((x) => x.toFixed(1)));
      const bars = hours!.querySelector('[data-part="bars"]')!.getAttribute('d')!;
      expect(/ H([\d.]+) V320 Z$/.exec(bars)?.[1]).toBe(xs.at(-1));
    },
  );

  it('follow the one period at the top of the start page and stand on one time axis', async () => {
    const t = await world();
    const { router } = start(t);
    const charts = await screen.findByTestId('home.availability.charts');
    await waitFor(() => expect(within(charts).getAllByTestId('uplot')).toHaveLength(2));
    const axes = () =>
      within(charts)
        .getAllByTestId('uplot')
        .map((chart) => chart.dataset.axis);
    const [day, below] = axes();
    expect(day).toMatch(/^\d+ \d+$/);
    expect(below).toBe(day);
    // one switch of the period for the whole page (`PeriodFilter`); the charts have none, but the one of the preview
    const switches = screen.getAllByRole('radiogroup', { name: 'Time range' });
    expect(switches).toHaveLength(1);
    expect(screen.getByTestId('home.filters')).toContainElement(switches[0]!);
    expect(within(switches[0]!).getAllByRole('radio')).toHaveLength(6);
    expect(within(switches[0]!).getByRole('radio', { checked: true })).toBe(screen.getByTestId('home.period.24h'));
    const read = t.client.of(HOURS).length;
    fireEvent.click(screen.getByTestId('home.period.7d'));
    // the choice is in the address, so a reload and a link keep it
    await waitFor(() => expect(router.state.location.search).toBe('?range=7d'));
    for (const chart of ['subscriptions.history', 'subscriptions.hours'])
      await waitFor(() => expect(within(charts).getByTestId(chart)).toHaveAttribute('data-range', '7d'));
    await waitFor(() => expect(within(charts).getAllByTestId('uplot')).toHaveLength(2));
    const [week, belowWeek] = axes();
    expect(belowWeek).toBe(week);
    const [from, to] = week!.split(' ').map(Number);
    expect(to! - from!).toBe(2 * 7 * 86_400);
    expect(t.client.of(HOURS)).toHaveLength(read + 1);
    fireEvent.click(within(charts).getByTestId('subscriptions.preview.switch'));
    await waitFor(() => expect(axes()[0]).not.toBe(week));
    expect(axes()[1]).toBe(axes()[0]);
    // the default leaves the address as it is without a choice
    fireEvent.click(screen.getByTestId('home.period.24h'));
    await waitFor(() => expect(router.state.location.search).toBe(''));
  });

  it.each([
    ['?range=30d', '30d'],
    ['?range=2w', '24h'],
  ])('open the period an address names, and the default for one the page does not know (%s)', async (search, id) => {
    const t = await world();
    mount(t, PAGES, `/o/${t.org}${search}`);
    expect(await screen.findByTestId('subscriptions.hours')).toHaveAttribute('data-range', id);
    expect(screen.getByTestId(`home.period.${id}`)).toHaveAttribute('aria-checked', 'true');
  });

  it('keep the opened composer in the address when the period of Home changes', async () => {
    const t = await world({ on: false });
    const { router } = mount(t, PAGES, `/o/${t.org}?new=1`);
    expect(await screen.findByTestId('home.screen')).toBeInTheDocument();
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    fireEvent.click(screen.getByTestId('home.period.7d'));
    await waitFor(() =>
      expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({ new: '1', range: '7d' }),
    );
    expect(screen.getByTestId('home.new')).toHaveAttribute('data-open', 'true');
    expect(await screen.findByTestId('subscriptions.hours')).toHaveAttribute('data-range', '7d');
  });

  it('stay without figures: the course and the bars say "No data"', async () => {
    const t = await world({ headline: false });
    t.client.on(HOURS, (_body, target) => hoursOf(target, 0));
    start(t);
    const charts = await screen.findByTestId('home.availability.charts');
    for (const chart of ['subscriptions.history', 'subscriptions.hours'])
      expect(await within(within(charts).getByTestId(chart)).findByTestId('monitoring.chart.empty')).toHaveTextContent(
        'No data',
      );
  });

  it('count the whole workspace on the start page while the hub has that on, never also the listed subscriptions', async () => {
    const t = await world();
    setActiveOrg(t.store, t.org);
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { [START_NET_FREE]: true, [WORKSPACE_USAGE]: true } } as never,
    }));
    start(t);
    expect(await screen.findByTestId('subscriptions.hours')).toHaveAttribute('data-scope', 'workspace');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/usage/hours`)).toHaveLength(1));
    expect(t.client.of(HOURS)).toEqual([]);
  });

  it('keep nothing of the start page waiting for the hours, which are asked for beside the figures', async () => {
    const t = await world();
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    t.client.on(HOURS, async (_body, target) => {
      await held;
      return hoursOf(target, 1250);
    });
    start(t);
    // the hours still open: every other part of the page is there, the course of net free drawn
    expect(await screen.findByTestId('home.availability.free')).toHaveTextContent('8.1% free');
    expect(await screen.findByTestId('uplot')).toHaveTextContent('Net free over time: DFX Workspace · Claude');
    for (const part of ['home.org-card', 'home.card.waiting', 'home.card.mine', 'home.situations'])
      expect(screen.getByTestId(part)).toBeInTheDocument();
    expect(screen.getByTestId('subscriptions.hours.loading')).toBeInTheDocument();
    // one read of the hours
    expect(t.client.of(HOURS)).toHaveLength(1);
    await act(async () => release());
    await waitFor(() => expect(screen.getAllByTestId('uplot')).toHaveLength(2));
  });

  it('leave everything else standing when the hours fail, and read them again with "Reload"', async () => {
    const t = await world();
    let fail = true;
    t.client.on(HOURS, (_body, target) => {
      // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
      if (fail) throw new HubError('unavailable', 200);
      return hoursOf(target, 1250);
    });
    start(t);
    const failed = await screen.findByTestId('subscriptions.hours.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(await screen.findByTestId('home.availability.free')).toHaveTextContent('8.1% free');
    expect(await screen.findByTestId('uplot')).toHaveTextContent('Net free over time');
    expect(screen.queryByTestId('subscriptions.load-failed')).toBeNull();
    expect(screen.getByTestId('home.card.mine')).toBeInTheDocument();
    const summaries = t.client.of(SUMMARY).length;
    fail = false;
    fireEvent.click(screen.getByTestId('subscriptions.hours.reload'));
    await waitFor(() => expect(screen.getAllByTestId('uplot')).toHaveLength(2));
    expect(screen.queryByTestId('subscriptions.hours.failed')).toBeNull();
    // the hours alone are read again
    expect(t.client.of(SUMMARY)).toHaveLength(summaries);
  });
});

describe('the switch of the start page', () => {
  it('shows Home with its composer while the hub has it off, and follows the hub', async () => {
    const t = await world({ on: false });
    start(t);
    expect(await screen.findByTestId('home.screen')).toBeInTheDocument();
    expect(screen.queryByTestId('home.netfree')).toBeNull();
    // Home with its composer ("New task with agent" opens it on the page), the organization card first
    expect(screen.getByTestId('home.new')).toBeInTheDocument();
    expect(screen.getByTestId('home.org-card')).toBeInTheDocument();
    // the prototype's Home always shows "Model availability": here as well, after the organization card
    const availability = await screen.findByTestId('home.availability');
    expect(
      screen.getByTestId('home.org-card').compareDocumentPosition(availability) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(await within(availability).findByTestId('home.availability.free')).toHaveTextContent('8.1% free');
    // the situations at their sub-page, linked once, as on the start page of net free
    expect(screen.queryByTestId('overview')).toBeNull();
    expect(screen.getByTestId('home.situations')).toHaveAttribute('href', `/o/${t.org}/situation`);
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Home$/);
    expect(screen.getByRole('heading', { level: 1 })).not.toHaveClass('sr-only');
    expect(screen.getByTestId('home.availability.subscriptions')).toHaveAttribute('href', '/subscriptions');
    expect(screen.queryByTestId('home.subscriptions')).toBeNull();
    act(() => switchTo(t, true));
    expect(await screen.findByTestId('home.netfree')).toBeInTheDocument();
    expect(screen.queryByTestId('home.screen')).toBeNull();
  });

  it('counts the open deploy requests of the reader in its first tile in both states of the switch', async () => {
    const request = 'ab'.repeat(32);
    const target = '0190f000-0000-7000-8000-0000000000d1';
    const link = `/deploy/${target}/${request}`;
    const item = {
      target,
      request,
      category: 'needs_decision',
      reason: 'approval',
      ref: `deploy:${target}:${request}`,
      link,
      since: '2026-12-21T09:00:00.000Z',
      not_after: '2099-12-22T09:00:00.000Z',
    };
    for (const on of [true, false]) {
      const t = await world({ on });
      t.client.on(`GET /v1/orgs/${t.org}/deploy-attention`, () => ({
        items: [{ ...item, wg: t.wg }],
        next_before: 'c1',
        total: 3,
      }));
      start(t);
      const page = await screen.findByTestId(on ? 'home.netfree' : 'home.screen');
      const tile = within(page).getByTestId('home.deploys');
      await waitFor(() => expect(tile).toHaveAttribute('data-count', '3'));
      expect(tile).toHaveAttribute('href', `/o/${t.org}/deploys`);
      // the first tile of the page (only the period, in place without the shell, before it), and no row of a request
      expect(screen.getByTestId('home.filters').nextElementSibling).toContainElement(tile);
      expect(page.querySelector(`a[href="${link}"]`)).toBeNull();
      expect(within(page).queryByTestId('home.deploys.open')).toBeNull();
      cleanup();
    }
  });
});

const QUOTA = 'GET /v1/platform/github-quota';

/** Makes the reader a platform admin in the browser's verified platform log. */
function asPlatformAdmin(t: CredWorld): void {
  const current = t.store.getState().orgs.platform!;
  const roles = new Map([[pairKey(t.me.id, 'inviter'), 1]]);
  setPlatform(t.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
}

/** One identity of the hub's answer over two steps. */
const quotaLine = (identity: string, values: (number | null)[], more: Record<string, unknown> = {}) => ({
  identity,
  kind: identity.split(':')[0],
  app: null,
  account: null,
  now: null,
  held: 0,
  values,
  ...more,
});
/** The platform's installation used up, with its reset 20 minutes from now, and an account with half of its quota. */
const EMPTY_INSTALLATION = quotaLine('installation:31', [40, 0], {
  app: 'dfx-agent',
  account: 'example-org',
  now: { limit: 6750, remaining: 0, percent: 0, reset_at: iso(NOW + 20 * 60_000) },
  held: 1234,
});
const HALF_ACCOUNT = quotaLine('account:7', [null, 50], { account: 'Example-User' });
/** The hub's free share of all identities, one of three usable. Neither the sums beside it nor the rows give this share:
 *  a browser that worked one out would show another (E-101). */
const FREE_QUOTA = {
  limit: 18_500,
  remaining: 6450,
  percent: 36.4,
  usable: 1,
  live: 3,
  reset_at: iso(NOW + 20 * 60_000),
};
/** The rows of the overview are the hub's: here the lines as they come, unless a test gives an order of its own. */
const quotaOf = (
  lines: readonly Record<string, unknown>[],
  scarcest: string | null,
  held = 1234,
  {
    rows = lines,
    state = scarcest === null ? 'none' : 'current',
    asOf = iso(NOW - 5000) as string | null,
    until = iso(NOW + 55_000),
    then = 'behind',
  } = {},
) => ({
  to: new Date(NOW + 300_000).toISOString(),
  times: [NOW / 1000 - 300, NOW / 1000],
  lines,
  scarcest,
  free: state === 'current' ? FREE_QUOTA : null,
  // the hub's clock runs with the browser's here
  kept: {
    state,
    as_of: asOf,
    valid_until: state === 'behind' ? null : until,
    then: state === 'behind' ? null : then,
    read_at: iso(Date.now()),
  },
  overview: {
    identities: rows
      .slice(0, 10)
      .map(({ identity, kind, app, account, now }) => ({ identity, kind, app, account, now })),
    more: rows.length > 10,
  },
  held,
  next_after: null,
});

describe('the section "GitHub quota" of "Model availability" (the owner\'s orders of 2026-12-27 and 2026-12-28)', () => {
  it('shows a platform admin one named line per identity, the zero as a value, and follows the period, in German', async () => {
    const t = await world();
    asPlatformAdmin(t);
    t.client.on(QUOTA, () => quotaOf([EMPTY_INSTALLATION, HALF_ACCOUNT], 'installation:31'));
    start(t, 'de');
    const part = await screen.findByTestId('subscriptions.github');
    const chart = await within(part).findByTestId('uplot');
    expect(chart).toHaveTextContent(
      'Freies GitHub-Kontingent im Verlauf: example-org (App dfx-agent), Konto Example-User',
    );
    expect(chart).toHaveAttribute('data-newest', '0 50');
    expect(chart).not.toHaveAttribute('data-palette');
    // on the time axis of the two charts above it
    const axes = screen.getAllByTestId('uplot').map((found) => found.dataset.axis);
    expect(axes).toHaveLength(3);
    expect(new Set(axes).size).toBe(1);
    expect(within(part).getByTestId('subscriptions.github.held')).toHaveTextContent(
      /^Im Zeitraum zurückgehaltene Anfragen: 1.234$/,
    );
    expect(t.client.of(QUOTA).map((call) => call.target)).toEqual(['/v1/platform/github-quota?range=24h']);
    fireEvent.click(screen.getByTestId('home.period.90d'));
    await waitFor(() => expect(screen.getByTestId('subscriptions.github')).toHaveAttribute('data-range', '90d'));
    await waitFor(() => expect(t.client.of(QUOTA).at(-1)?.target).toBe('/v1/platform/github-quota?range=90d'));
  });

  it('opens with the large figure of the free share of all identities, as "Model availability" does, in German', async () => {
    const t = await world();
    asPlatformAdmin(t);
    t.client.on(QUOTA, () => quotaOf([EMPTY_INSTALLATION, HALF_ACCOUNT], 'installation:31'));
    start(t, 'de');
    const part = await screen.findByTestId('subscriptions.github');
    const figure = await within(part).findByTestId('subscriptions.github.free');
    expect(figure).toHaveTextContent(/^36,4\s%\sfrei$/);
    // the same look as the figure of the card, and its bar beside it with the free share as its width
    expect(figure.className).toBe((await screen.findByTestId('home.availability.free')).className);
    expect(figure.nextElementSibling!.firstElementChild).toHaveStyle({ width: '36.4%' });
    expect(within(part).getByRole('heading', { name: 'GitHub-Kontingent' })).toBeInTheDocument();
    expect(within(part).getByTestId('subscriptions.github.usable')).toHaveTextContent(
      /^1 von 3 GitHub-Zugängen nutzbar$/,
    );
    expect(within(part).getByTestId('subscriptions.github.scarcest')).toHaveTextContent(
      /^Knappster Zugang wieder voll in 20\sMin\.$/,
    );
    // figure, rows, chart: in this order
    const [rows, chart] = [
      within(part).getByTestId('subscriptions.github.rows'),
      within(part).getByTestId('monitoring.chart'),
    ];
    expect(figure.compareDocumentPosition(rows)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(rows.compareDocumentPosition(chart)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    // the (i) says what counts, and nothing in the section names a used share
    fireEvent.click(within(part).getByTestId('subscriptions.github.info'));
    const info = await screen.findByText(/^Die freien Anteile aller GitHub-Zugänge .*multipliziert/);
    expect(info).toBeVisible();
    expect(info).not.toHaveTextContent(/gemeinsam|zusammen/);
    expect(part).not.toHaveTextContent(/verbraucht|Auslastung|belegt/);
  });

  it("shows one row per identity with its free share and the time to its reset, in the hub's order, in German", async () => {
    const t = await world();
    asPlatformAdmin(t);
    const now = { limit: 5000, remaining: 3675, percent: 73.5, reset_at: iso(NOW + 40 * 60_000) };
    const free = quotaLine('account:8', [80, 73.5], { account: 'Other-User', now });
    // neither the order of the lines nor one by the share: the browser shows the one it gets (E-101)
    const inOrder = [EMPTY_INSTALLATION, free, HALF_ACCOUNT];
    t.client.on(QUOTA, () =>
      quotaOf([HALF_ACCOUNT, free, EMPTY_INSTALLATION], 'installation:31', 1234, { rows: inOrder }),
    );
    start(t, 'de');
    const rows = await screen.findAllByTestId('subscriptions.github.rows.list.item');
    expect(rows.map((row) => within(row).getByTestId('subscriptions.github.row.name').textContent)).toEqual([
      'example-org (App dfx-agent)',
      'Konto Other-User',
      'Konto Example-User',
    ]);
    expect(within(rows[0]!).getByTestId('subscriptions.github.row.free')).toHaveTextContent(/^0\s%\sfrei$/);
    // nothing left is red at the figure: its bar is empty
    expect(within(rows[0]!).getByTestId('subscriptions.github.row.free')).toHaveClass('text-red-800');
    expect(within(rows[1]!).getByTestId('subscriptions.github.row.free')).toHaveClass('text-gray-900');
    expect(within(rows[1]!).getByTestId('subscriptions.github.row.free')).toHaveTextContent(/^73,5\s%\sfrei$/);
    expect(within(rows[1]!).getByTestId('subscriptions.github.row.reset')).toHaveTextContent(
      /^wieder voll in 40\sMin\.$/,
    );
    // the bar of the large figure, its fill the free share
    const [none, most] = [0, 1].map((at) => within(rows[at]!).getByTestId('subscriptions.github.row.bar'));
    expect(none!.firstElementChild).toHaveStyle({ width: '0%' });
    expect(most!.firstElementChild).toHaveStyle({ width: '73.5%' });
    // no live window: said in words, never a number
    expect(within(rows[2]!).getByTestId('subscriptions.github.row.none')).toHaveTextContent(
      /^zurzeit kein Stand von GitHub$/,
    );
    expect(rows[2]).not.toHaveTextContent('%');
    expect(screen.queryByTestId('subscriptions.github.rows.show-all')).toBeNull();
  });

  it("keeps an order of the hub's rows that no figure of theirs explains", async () => {
    const t = await world();
    asPlatformAdmin(t);
    const now = { limit: 5000, remaining: 4500, percent: 90, reset_at: iso(NOW + 40 * 60_000) };
    const rows = [HALF_ACCOUNT, quotaLine('account:8', [1, 90], { now }), EMPTY_INSTALLATION];
    t.client.on(QUOTA, () => quotaOf([EMPTY_INSTALLATION, HALF_ACCOUNT], 'installation:31', 0, { rows }));
    start(t);
    await screen.findAllByTestId('subscriptions.github.rows.list.item');
    expect(screen.getAllByTestId('subscriptions.github.row.name').map((name) => name.textContent)).toEqual([
      'Account Example-User',
      'GitHub account 8',
      'example-org (App dfx-agent)',
    ]);
  });

  it.each([
    ['renewing', iso(NOW - 5000), /^Der freie Anteil ist gerade nicht aktuell: Er wird in Kürze neu berechnet\.$/],
    ['behind', iso(NOW - 5 * 60_000), /^Der freie Anteil ist nicht aktuell \(zuletzt berechnet vor 5\sMin\.\)\.$/],
    ['behind', null, /^Der freie Anteil ist noch nicht berechnet\.$/],
  ])('says in words that the kept figure is not the current one (%s, %s), in German', async (state, asOf, words) => {
    const t = await world();
    asPlatformAdmin(t);
    const now = { limit: 5000, remaining: 3675, percent: 73.5, reset_at: iso(NOW + 40 * 60_000) };
    const live = quotaLine('account:8', [80, 73.5], { account: 'Other-User', now });
    t.client.on(QUOTA, () => quotaOf([live], null, 0, { state, asOf }));
    start(t, 'de');
    const summary = await screen.findByTestId('subscriptions.github.summary');
    expect(within(summary).getByTestId('subscriptions.github.outdated')).toHaveTextContent(words);
    // never a share, and never that nothing runs: the row beside it still has a live window
    expect(summary).not.toHaveTextContent('%');
    expect(screen.queryByTestId('subscriptions.github.none')).toBeNull();
    expect(screen.queryByTestId('subscriptions.github.free')).toBeNull();
    expect(screen.getByTestId('subscriptions.github.row.free')).toHaveTextContent(/^73,5\s%\sfrei$/);
  });

  it('reads the figures again as soon as the hub has worked them out anew', async () => {
    const t = await world();
    asPlatformAdmin(t);
    const timeouts = vi.spyOn(globalThis, 'setTimeout');
    let state = 'renewing';
    t.client.on(QUOTA, () => quotaOf([EMPTY_INSTALLATION], 'installation:31', 0, { state }));
    start(t);
    expect(await screen.findByTestId('subscriptions.github.outdated')).toBeInTheDocument();
    const [again, ...more] = timeouts.mock.calls.filter(([, delay]) => delay === RENEW_MS);
    expect(more).toEqual([]);
    const reads = t.client.of(QUOTA).length;
    state = 'current';
    await act(async () => (again![0] as () => void)());
    expect(await screen.findByTestId('subscriptions.github.free')).toHaveTextContent(/^36.4% free$/);
    expect(t.client.of(QUOTA)).toHaveLength(reads + 1);
    // once they are the current ones, the next read is the one of every minute
    expect(timeouts.mock.calls.filter(([, delay]) => delay === RENEW_MS)).toHaveLength(1);
    timeouts.mockRestore();
  });

  it('takes the figure away at the moment the hub names as its end and reads again at once', async () => {
    const t = await world();
    asPlatformAdmin(t);
    const timeouts = vi.spyOn(globalThis, 'setTimeout');
    /** Runs what the page set for `delay` from its last read, at `at` on the mounted clock. */
    const elapse = async (delay: number, at: number) => {
      const due = timeouts.mock.calls.filter(([, wait]) => wait === delay);
      expect(due).toHaveLength(1);
      vi.setSystemTime(at);
      await act(async () => (due[0]![0] as () => void)());
    };
    let until = NOW + 30_007;
    let held: Promise<void> | null = null;
    let release: () => void = () => undefined;
    t.client.on(QUOTA, async () => {
      await held;
      return quotaOf([EMPTY_INSTALLATION], 'installation:31', 0, { until: iso(until), then: 'renewing' });
    });
    start(t);
    await screen.findByTestId('subscriptions.github.free');
    const reads = t.client.of(QUOTA).length;
    // five seconds ahead of it: no pass has renewed the figure, so it keeps its end
    await elapse(25_007, NOW + 25_009);
    await waitFor(() => expect(timeouts.mock.calls.some(([, wait]) => wait === 4_998)).toBe(true));
    expect(t.client.of(QUOTA)).toHaveLength(reads + 1);
    expect(screen.getByTestId('subscriptions.github.free')).toBeInTheDocument();
    held = new Promise<void>((done) => (release = done));
    await elapse(4_998, until);
    // gone before the hub has answered, with the reason in words
    expect(screen.queryByTestId('subscriptions.github.free')).toBeNull();
    expect(screen.getByTestId('subscriptions.github.outdated')).toHaveAttribute('data-state', 'renewing');
    expect(t.client.of(QUOTA)).toHaveLength(reads + 2);
    until = NOW + 90_000;
    await act(async () => release());
    expect(await screen.findByTestId('subscriptions.github.free')).toHaveTextContent(/^36.4% free$/);
    expect(screen.queryByTestId('subscriptions.github.outdated')).toBeNull();
    timeouts.mockRestore();
  });

  it.each([
    ['before the next poll', 1_003, false],
    ['while the next poll is still out', 12_009, true],
  ])('ends "renewing" at the moment the hub names, %s, in German', async (_when, left, polled) => {
    const t = await world();
    asPlatformAdmin(t);
    const timeouts = vi.spyOn(globalThis, 'setTimeout');
    /** Runs the one timer the page set for `delay` from its first answer, at its time on the mounted clock. */
    const elapse = async (delay: number) => {
      const due = timeouts.mock.calls.filter(([, wait]) => wait === delay);
      expect(due).toHaveLength(1);
      vi.setSystemTime(NOW + delay);
      await act(async () => (due[0]![0] as () => void)());
    };
    let answer = { state: 'renewing', asOf: iso(NOW - 5 * 60_000), until: iso(NOW + left), then: 'behind' };
    let held: Promise<void> | null = null;
    let release: () => void = () => undefined;
    t.client.on(QUOTA, async () => {
      await held;
      return quotaOf([EMPTY_INSTALLATION], 'installation:31', 0, answer);
    });
    start(t, 'de');
    expect(await screen.findByTestId('subscriptions.github.outdated')).toHaveAttribute('data-state', 'renewing');
    const reads = t.client.of(QUOTA).length;
    held = new Promise<void>((done) => (release = done));
    if (polled) {
      await elapse(RENEW_MS);
      expect(t.client.of(QUOTA)).toHaveLength(reads + 1);
      expect(screen.getByTestId('subscriptions.github.outdated')).toHaveAttribute('data-state', 'renewing');
    }
    await elapse(left);
    // the next state with the time of the last pass, before the hub has answered again
    const outdated = screen.getByTestId('subscriptions.github.outdated');
    expect(outdated).toHaveAttribute('data-state', 'behind');
    expect(outdated).toHaveTextContent(/^Der freie Anteil ist nicht aktuell \(zuletzt berechnet vor 5\sMin\.\)\.$/);
    expect(t.client.of(QUOTA)).toHaveLength(reads + (polled ? 2 : 1));
    // and the answer that comes later stands in its place
    answer = { state: 'current', asOf: iso(NOW + left), until: iso(NOW + 90_000), then: 'behind' };
    await act(async () => release());
    expect(await screen.findByTestId('subscriptions.github.free')).toHaveTextContent(/^36,4\s%\sfrei$/);
    expect(screen.queryByTestId('subscriptions.github.outdated')).toBeNull();
    timeouts.mockRestore();
  });

  it('shows no figure whose end came while it was read, and reads again seconds later', async () => {
    const t = await world();
    asPlatformAdmin(t);
    const timeouts = vi.spyOn(globalThis, 'setTimeout');
    t.client.on(QUOTA, () => {
      const answer = quotaOf([EMPTY_INSTALLATION], 'installation:31', 0, { until: iso(NOW + 1_000) });
      vi.setSystemTime(NOW + 2_000);
      return answer;
    });
    start(t);
    // what follows is the state the hub names, here that its job is overdue
    expect(await screen.findByTestId('subscriptions.github.outdated')).toHaveAttribute('data-state', 'behind');
    expect(screen.queryByTestId('subscriptions.github.free')).toBeNull();
    expect(timeouts.mock.calls.filter(([, delay]) => delay === RENEW_MS)).toHaveLength(1);
    timeouts.mockRestore();
  });

  it.each(['answer', 'failure'])(
    'leaves out an older %s that comes after a newer answer, whose end still takes the figure away',
    async (older) => {
      const t = await world();
      asPlatformAdmin(t);
      const timeouts = vi.spyOn(globalThis, 'setTimeout');
      const cleared = vi.spyOn(globalThis, 'clearTimeout');
      const waiting: (() => void)[] = [];
      let hold = false;
      let until = NOW + 30_007;
      let held = 1;
      t.client.on(QUOTA, async () => {
        const answer = quotaOf([EMPTY_INSTALLATION], 'installation:31', held, { until: iso(until), then: 'renewing' });
        const [first, waits] = [waiting.length === 0, hold];
        if (waits) await new Promise<void>((done) => waiting.push(done));
        if (waits && first && older === 'failure') throw new HubError('unavailable', 503);
        return answer;
      });
      /** Runs the one timer the page set for `delay`. */
      const elapse = async (delay: number, at: number) => {
        const due = timeouts.mock.calls.filter(([, wait]) => wait === delay);
        expect(due).toHaveLength(1);
        vi.setSystemTime(at);
        await act(async () => (due[0]![0] as () => void)());
      };
      start(t);
      await screen.findByTestId('subscriptions.github.free');
      hold = true;
      // the read ahead of the end is still out when the end comes, which it does not delay
      await elapse(25_007, NOW + 25_007);
      expect(waiting).toHaveLength(1);
      until = NOW + 90_011;
      held = 2;
      await elapse(30_007, NOW + 30_007);
      expect(screen.queryByTestId('subscriptions.github.free')).toBeNull();
      expect(waiting).toHaveLength(2);
      await act(async () => waiting[1]!());
      expect(await screen.findByTestId('subscriptions.github.free')).toHaveTextContent(/^36.4% free$/);
      expect(screen.getByTestId('subscriptions.github.held')).toHaveTextContent(/: 2$/);
      const timer = timeouts.mock.results[timeouts.mock.calls.findIndex(([, wait]) => wait === 60_004)]!.value;
      await act(async () => waiting[0]!());
      // neither its figures nor its failure, and the end of the newer answer stands
      expect(screen.getByTestId('subscriptions.github.free')).toBeInTheDocument();
      expect(screen.getByTestId('subscriptions.github.held')).toHaveTextContent(/: 2$/);
      expect(screen.queryByTestId('subscriptions.github.failed')).toBeNull();
      expect(cleared.mock.calls.some(([found]) => found === timer)).toBe(false);
      await elapse(60_004, until);
      expect(screen.getByTestId('subscriptions.github.outdated')).toHaveAttribute('data-state', 'renewing');
      cleared.mockRestore();
      timeouts.mockRestore();
    },
  );

  it('shows ten rows and leads to all of them with the chosen period', async () => {
    const t = await world();
    asPlatformAdmin(t);
    const lines = Array.from({ length: 11 }, (_, index) => quotaLine(`account:${index + 1}`, [1, 2]));
    t.client.on(QUOTA, () => quotaOf(lines, null));
    start(t);
    expect(await screen.findAllByTestId('subscriptions.github.rows.list.item')).toHaveLength(10);
    const all = screen.getByTestId('subscriptions.github.rows.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).toHaveAttribute('href', `/o/${t.org}/github-quota?range=24h`);
  });

  it('is read again every minute while the page is open', async () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await world();
    asPlatformAdmin(t);
    t.client.on(QUOTA, () => quotaOf([HALF_ACCOUNT], 'account:7'));
    start(t);
    await screen.findByTestId('subscriptions.github.held');
    const reads = t.client.of(QUOTA).length;
    await act(async () => vi.advanceTimersByTime(60_000));
    expect(t.client.of(QUOTA)).toHaveLength(reads + 1);
  });

  it('writes the zero and its time in the data table', async () => {
    const t = await world();
    asPlatformAdmin(t);
    t.client.on(QUOTA, () => quotaOf([EMPTY_INSTALLATION], 'installation:31'));
    start(t);
    const part = await screen.findByTestId('subscriptions.github');
    fireEvent.click(await within(part).findByTestId('monitoring.chart.table-toggle'));
    expect(within(part).getByRole('table')).toHaveTextContent(/12:10:000%12:05:0040%/);
  });

  it('is neither shown to nor asked for by anybody else', async () => {
    const t = await world();
    start(t);
    await screen.findByTestId('home.availability.free');
    await waitFor(() => expect(screen.getAllByTestId('uplot')).toHaveLength(2));
    expect(screen.queryByTestId('subscriptions.github')).toBeNull();
    expect(t.client.of(QUOTA)).toHaveLength(0);
  });

  it('says that nothing runs and that a period is empty, for a platform admin without a subscription', async () => {
    const t = await world();
    asPlatformAdmin(t);
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, (_body, target) => summaryOf(target, () => none(target), []));
    across(t, 0);
    t.client.on(QUOTA, () => quotaOf([], null, 0));
    start(t);
    await screen.findByTestId('home.availability.empty');
    const part = await screen.findByTestId('subscriptions.github');
    expect(await within(part).findByTestId('subscriptions.github.none')).toHaveTextContent(
      'GitHub reports no running quota at the moment.',
    );
    // no invented figure, and no empty list
    expect(within(part).queryByTestId('subscriptions.github.free')).toBeNull();
    expect(within(part).queryByTestId('subscriptions.github.usable')).toBeNull();
    expect(within(part).queryByTestId('subscriptions.github.rows')).toBeNull();
    expect(part).not.toHaveTextContent('%');
    expect(within(part).getByTestId('monitoring.chart.empty')).toBeInTheDocument();
    expect(within(part).getByTestId('subscriptions.github.held')).toHaveTextContent(/: 0$/);
  });

  it('says that it loads, then a failed read with its code and "Reload"', async () => {
    const t = await world();
    asPlatformAdmin(t);
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    let fail = true;
    t.client.on(QUOTA, async () => {
      await held;
      if (fail) throw new HubError('unavailable', 503);
      // the hub names the current share above zero as it is
      const now = { limit: 5000, remaining: 2500, percent: 50, reset_at: iso(NOW + 60_000) };
      return quotaOf([{ ...HALF_ACCOUNT, now }], 'account:7');
    });
    start(t);
    expect(await screen.findByTestId('subscriptions.github.loading')).toBeInTheDocument();
    await act(async () => release());
    expect(await screen.findByTestId('subscriptions.github.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('subscriptions.github.reload'));
    expect(await screen.findByTestId('subscriptions.github.row.free')).toHaveTextContent(/^50% free$/);
    expect(screen.queryByTestId('subscriptions.github.failed')).toBeNull();
  });

  it('takes the figures of an earlier read away when a later one is denied, until one succeeds', async () => {
    const t = await world();
    asPlatformAdmin(t);
    const intervals = vi.spyOn(globalThis, 'setInterval');
    let denied = false;
    t.client.on(QUOTA, () => {
      if (denied) throw new HubError('forbidden', 403);
      return quotaOf([EMPTY_INSTALLATION], 'installation:31');
    });
    start(t);
    expect(await screen.findByTestId('subscriptions.github.free')).toHaveTextContent(/^36.4% free$/);
    denied = true;
    const refreshes = intervals.mock.calls.filter(([, delay]) => delay === REFRESH_MS);
    intervals.mockRestore();
    await act(async () => refreshes.forEach(([tick]) => (tick as () => void)()));
    expect(await screen.findByTestId('subscriptions.github.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('subscriptions.github.free')).toBeNull();
    expect(screen.queryByTestId('subscriptions.github.rows')).toBeNull();
    expect(within(screen.getByTestId('subscriptions.github')).queryByTestId('uplot')).toBeNull();
    denied = false;
    fireEvent.click(screen.getByTestId('subscriptions.github.reload'));
    expect(await screen.findByTestId('subscriptions.github.free')).toHaveTextContent(/^36.4% free$/);
  });

  it('gives more than four identities a colour each', async () => {
    const t = await world();
    asPlatformAdmin(t);
    t.client.on(QUOTA, () =>
      quotaOf(
        [1, 2, 3, 4, 5].map((id) => quotaLine(`account:${id}`, [1, 2])),
        null,
      ),
    );
    start(t);
    const part = await screen.findByTestId('subscriptions.github');
    expect(await within(part).findByTestId('uplot')).toHaveAttribute('data-palette', '8');
  });

  it('takes no answer after the page is left', async () => {
    const t = await world();
    asPlatformAdmin(t);
    const releases: (() => void)[] = [];
    t.client.on(QUOTA, async () => {
      const fails = releases.length === 1;
      await new Promise<void>((done) => releases.push(done));
      if (fails) throw new HubError('unavailable', 503);
      return quotaOf([], null);
    });
    start(t);
    fireEvent.click(await screen.findByTestId('home.period.7d'));
    await waitFor(() => expect(releases).toHaveLength(2));
    cleanup();
    await act(async () => releases.forEach((release) => release()));
    expect(screen.queryByTestId('subscriptions.github')).toBeNull();
  });

  it.each([
    ['installation:31', { app: 'dfx-agent', account: 'example-org' }, 'example-org (App dfx-agent)'],
    ['installation:31', { app: 'dfx-agent' }, 'App dfx-agent, installation 31'],
    ['installation:31', {}, 'App installation 31'],
    ['app:9', { app: 'dfx-agent' }, 'App dfx-agent itself'],
    ['app:9', {}, 'GitHub App 9'],
    ['account:7', { account: 'Example-User' }, 'Account Example-User'],
    ['account:7', {}, 'GitHub account 7'],
    ['key:abcdef0123456789abcdef0123456789', {}, 'Access token abcdef'],
  ])('names %s with %o', (identity, more, name) => {
    const { t } = createI18n('en');
    expect(quotaName(t, quotaLine(identity, [], more) as never)).toBe(name);
  });
});
