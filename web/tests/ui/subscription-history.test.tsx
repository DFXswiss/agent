// U-WEB-ui-subscriptions (SUB-HISTORY, ADR-091 sections 3c and 3d as of 2026-12-07): the course of "net free" at the
// very top of `/subscriptions` – one line per category and provider (uPlot replaced here, drawn in the browser specs),
// the data table with the exact values, the range switch (1 h, 5 h, 24 h, 7, 30, 90 days), the switch "Fable" of the
// page, loading while the course of a new range is read, and answers that arrive after the page was left; the preview
// as long as the range ("now" in the middle of the axis) with its switch, its sentence, its rows in the data table and
// the milestones of the next 7 days. Course, previews and milestones are the hub's (`history`, `ahead` and `preview` of
// `GET /v1/me/subscriptions/summary`, read with the window of the chosen range and its lead step): the chart shows
// exactly those values.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { I18nProvider } from '../../src/ui/i18n';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { PreviewHeld, PreviewMilestones } from '../../src/ui/subscriptions/FreePreview';
import { TICK_MS } from '../../src/ui/subscriptions/texts';
import { COURSE_WAIT_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import {
  account,
  answer,
  assertServedPair,
  figure,
  headline,
  iso,
  part,
  preview,
  section,
  storedWindow,
  SUMMARY,
  variant,
} from '../core/subscriptions/answer';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';

/** Every data object the chart was drawn with, in order (`drawn`): a new object is a new `setData` of the real chart. */
const { drawn } = vi.hoisted(() => ({ drawn: [] as unknown[] }));

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    data: { x: readonly number[] };
    preview?: {
      from: number;
      caption: string;
      short: string;
      now: string;
      mark: string;
      top: number;
      span?: readonly [number, number];
    };
    axis?: { span: readonly [number, number] };
  }) => {
    drawn.push(props.data);
    return (
      <p
        data-testid="uplot"
        data-points={props.data.x.length}
        data-from={props.preview?.from}
        data-span={props.preview?.span?.join(' ')}
        data-axis={props.axis?.span.join(' ')}
        data-first={props.data.x[0]}
        data-last={props.data.x.at(-1)}
      >
        {`${props.title}: ${props.labels.join(', ')}`}
        {props.preview !== undefined &&
          ` | ${[props.preview.caption, props.preview.short, props.preview.now, props.preview.mark, props.preview.top].join(' | ')}`}
      </p>
    );
  },
}));

const NOW = T0 + 10 * 60_000;
const H = 3600_000;
const DAY_MS = 24 * H;
const SUB = '0190f000-0000-7000-8000-000000000501';

/** The window the stored course of 24 hours covers at the app's clock (`T0` in the test world), with its lead step
 *  (`storedWindow`, SUB-COURSE), and the 24 hours without it. */
const READ = storedWindow('24h', T0);
const DAY = { ...READ, from: READ.from + READ.step * 1000 };

/** The course as the hub stored it for the range of the query: every step of its window, a gap but in the newest two. */
const course = (query: URLSearchParams, free: number) => {
  const window = storedWindow(query.get('range')!, T0);
  const [since, until, step] = [window.from, window.to, window.step * 1000];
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
        values: x.map((_, index) => [30, free][index - x.length + 2] ?? null),
      },
    ],
  };
};

const MILESTONES = [
  { mark: 50, at: iso(NOW) },
  { mark: 75, at: iso(NOW + 3 * H) },
  { mark: 100, at: iso(NOW + 3 * H) },
];

/** The chart's preview over `length` ms: `free` now, 100 % from 3 hours on (when that lies inside it). */
const ahead = (free: number, length: number) =>
  preview(
    NOW,
    [
      {
        category: 'workspace',
        provider: 'claude',
        values: length > 3 * H ? [free, 100, 100] : [free, free],
        // the page names the milestones of the 7 days (`preview`), never these
        milestones: null,
      },
    ],
    length > 3 * H ? [NOW, NOW + 3 * H, NOW + length] : [NOW, NOW + length],
    length,
  );

/** The figures of the one subscription for `query`: `free` now, recovering to 100 % in 3 hours. */
const figures = (free: number, query: URLSearchParams, milestones: unknown = MILESTONES) =>
  variant(NOW, [account(SUB, { measured_at: iso(NOW - 5 * 60_000), state: 'usable', figure: figure(free, true) })], {
    sections: [
      section('workspace', [part(SUB, free)], {
        headline: headline(free, 1, NOW - 5 * 60_000),
        counted: 1,
        usable: 1,
      }),
    ],
    preview: preview(
      NOW,
      [{ category: 'workspace', provider: 'claude', values: [free, 100, 100], milestones }],
      [NOW, NOW + 3 * H, NOW + 7 * DAY_MS],
    ),
    ahead: query.has('ahead') ? ahead(free, Number(query.get('ahead')) * 1000) : null,
    history: query.has('range') ? course(query, free) : null,
  });

const queryOf = (target: string) => new URLSearchParams(target.split('?')[1]);

async function world(milestones: unknown = MILESTONES): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: [
      {
        id: SUB,
        owner_id: t.me.id,
        primary: false,
        version: 1,
        epoch: 1,
        created_at: iso(NOW),
        updated_at: iso(NOW),
        // the reading the hub's row of it comes from (`measured_at` of `figures`)
        reading: { fetched_at: iso(NOW - 5 * 60_000), device_id: null, unreadable: false, windows: [] },
      },
    ],
  }));
  const record = await storedRecord(
    t,
    KIND,
    { ...SUBSCRIPTION, name: 'Team', use: { pool: true, orgs: [] } },
    { id: SUB },
  );
  t.client.on(`GET /v1/subscriptions/${SUB}`, () => ({ owner_id: t.me.id, primary: false, record }));
  // the course of the window asked for, the general figures 54 %, for Fable 15 %
  t.client.on(SUMMARY, (_body, target) => {
    const query = queryOf(target);
    return answer(
      NOW,
      figures(54, query, milestones),
      figures(15, query, milestones === null ? null : MILESTONES.map((found) => ({ ...found, at: iso(NOW + 3 * H) }))),
    );
  });
  await assertServedPair(t.client);
  return t;
}

/** The landing page: its charts are open at the top (owner, 2026-12-11), no parameter needed. */
const page = (t: CredWorld) =>
  mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');

/** The query of the newest read of the summary. */
const lastQuery = (t: CredWorld) => queryOf(t.client.of(SUMMARY).at(-1)!.target);

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the course of "net free"', () => {
  it('stands open above the list with a line per category and provider, the values of the hub, and "Fable"', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    expect(await within(section_).findByTestId('uplot')).toHaveTextContent(
      'Net free over time: DFX Workspace · Claude',
    );
    // below the figures, above the closed list of the page, in the open section of the charts
    const figures = screen.getByTestId('subscriptions.overview.figures');
    expect(figures.compareDocumentPosition(section_) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const card = screen.getByTestId('subscriptions.list.card');
    expect(section_.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // the card table "Subscriptions" below, open as the prototype's
    expect(card).toBeVisible();
    expect(screen.getByTestId('subscriptions.charts')).toContainElement(section_);
    expect(screen.getByTestId('subscriptions.history.range.label')).toHaveTextContent('Time range');
    // the summary is read with the range of 24 hours (the hub's stored course of it) and a preview of 24 hours
    expect(Object.fromEntries(lastQuery(t))).toMatchObject({ range: '24h', ahead: '86400' });
    expect(lastQuery(t).has('since')).toBe(false);
    // the course alone (the switch "Preview" off): the 288 steps of the range without the lead
    // step, newest first, a gap as "–"
    fireEvent.click(screen.getByTestId('subscriptions.preview.switch'));
    fireEvent.click(within(section_).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section_).getAllByTestId('monitoring.chart.table.row');
    expect(rows).toHaveLength(288);
    expect(rows[0]).toHaveTextContent(/54%$/);
    expect(rows[1]).toHaveTextContent(/30%$/);
    expect(rows[2]).toHaveTextContent('–');
    expect(within(section_).getByTestId('uplot')).toHaveAttribute('data-first', String(DAY.from / 1000));
    // the switch "Fable" of the page: the course of what is left for Fable, read behind the shown variant (SUB-VARIANT)
    // and read again with the switch
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(await within(section_).findByTestId('uplot')).toHaveTextContent(
      'Net free for Fable over time: DFX Workspace · Claude',
    );
    expect(within(section_).getAllByTestId('monitoring.chart.table.row')[0]).toHaveTextContent(/15%$/);
    const asked = t.client.of(SUMMARY).map((call) => new URLSearchParams(call.target.split('?')[1]).get('variant'));
    expect(asked[0]).toBe('general');
    expect(asked.slice(1)).toContain('fable');
  });

  it('keeps the preview switched off while the variant switched to is still read (SUB-VARIANT)', async () => {
    const t = await world();
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    // the shown variant at once, every read of the other one only once released
    t.client.on(SUMMARY, async (_body: unknown, target: string) => {
      const query = queryOf(target);
      if (query.get('variant') === 'fable') await held;
      return answer(NOW, figures(54, query), figures(15, query));
    });
    page(t);
    await within(await screen.findByTestId('subscriptions.history')).findByTestId('uplot');
    fireEvent.click(screen.getByTestId('subscriptions.preview.switch'));
    expect(screen.getByTestId('subscriptions.preview.switch')).not.toBeChecked();
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    // the charts are gone while the variant switched to is read
    expect(screen.queryByTestId('subscriptions.charts')).toBeNull();
    await act(async () => release());
    const section_ = await screen.findByTestId('subscriptions.history');
    expect(await within(section_).findByTestId('uplot')).toHaveTextContent(
      'Net free for Fable over time: DFX Workspace · Claude',
    );
    // the switch still off, and the chart the course alone
    expect(screen.getByTestId('subscriptions.preview.switch')).not.toBeChecked();
    expect(within(section_).getByTestId('uplot')).not.toHaveAttribute('data-from');
  });

  it('previews as far as the range: the recovery without further use, its milestones, and the switch', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    const chart = await within(section_).findByTestId('uplot');
    const toggle = screen.getByTestId('subscriptions.preview.switch');
    expect(toggle).toBeChecked();
    // its name is "Preview" alone (2026-12-07: "Vorschau" instead of "Vorschau gleich lang wie der Zeitraum")
    expect(screen.getByRole('checkbox', { name: 'Preview' })).toBe(toggle);
    // the sentence about it behind the (i) beside the chart's title
    const note = within(section_).getByTestId('subscriptions.preview.note');
    expect(note).toHaveAccessibleName('What “Net free over time” shows');
    fireEvent.click(note);
    expect(screen.getByTestId('subscriptions.preview.note.text')).toHaveTextContent(
      'Right of “now”: how net free recovers if nothing more is used from now on – every step is the reset of a window or a release.',
    );
    fireEvent.click(screen.getByTestId('subscriptions.preview.note.close'));
    // the chart continues from the hub's now with the preview's texts
    expect(chart).toHaveAttribute('data-from', String(NOW / 1000));
    expect(chart).toHaveTextContent('| Preview · without further use | Preview | now | preview | 100');
    // the steps of the last 24 hours before now, then the hub's 3 points of the preview up to 24 hours after now:
    // "now" in the middle of the axis
    const steps = Array.from({ length: 289 }, (_, index) => READ.from + index * READ.step * 1000);
    const kept = steps.filter((at) => at > NOW - DAY_MS && at < NOW);
    expect(kept.length).toBeLessThan(288);
    // and before them the one step that holds the left end of the axis
    expect(chart).toHaveAttribute('data-points', String(1 + kept.length + 3));
    const first = Number(chart.getAttribute('data-first')) * 1000;
    expect(first).toBeLessThanOrEqual(NOW - DAY_MS);
    expect(first + READ.step * 1000).toBeGreaterThan(NOW - DAY_MS);
    expect(chart).toHaveAttribute('data-span', `${(NOW - DAY_MS) / 1000} ${(NOW + DAY_MS) / 1000}`);
    expect(chart).toHaveAttribute('data-last', String((NOW + DAY_MS) / 1000));
    fireEvent.click(within(section_).getByTestId('monitoring.chart.table-toggle'));
    const rows = within(section_).getAllByTestId('monitoring.chart.table.row');
    expect(rows.slice(0, 4).map((row) => row.getAttribute('data-kind'))).toEqual([
      'preview',
      'preview',
      'now',
      'measured',
    ]);
    expect(rows[0]).toHaveTextContent(/· preview100%$/);
    expect(rows[2]).toHaveTextContent(/· now54%$/);
    // now: the figure the list shows, both the hub's
    expect(screen.getByTestId('subscriptions.overview.figure.free')).toHaveTextContent(/54% free$/);
    // the milestones are folded behind their line (owner, 2026-12-11, ADR-796 section 8); a click opens them
    const milestones = within(section_).getByTestId('subscriptions.preview.milestones');
    expect(milestones).toHaveAttribute('data-open', 'false');
    const fold = within(milestones).getByTestId('subscriptions.preview.milestones.toggle');
    expect(fold).toHaveTextContent('When free again – without further use');
    expect(fold).toHaveAttribute('aria-expanded', 'false');
    expect(within(milestones).queryByTestId('subscriptions.preview.line')).toBeNull();
    fireEvent.click(fold);
    expect(milestones).toHaveAttribute('data-open', 'true');
    const line = within(milestones).getByTestId('subscriptions.preview.line');
    expect(line).toHaveAttribute('data-line', 'workspace:claude');
    expect(within(milestones).getByRole('table', { name: 'DFX Workspace · Claude' })).toBe(line);
    const marks = within(line).getAllByTestId('subscriptions.preview.mark');
    expect(marks.map((mark) => mark.getAttribute('data-mark'))).toEqual(['50', '75', '100']);
    expect(marks[0]).toHaveTextContent('50% freealready now');
    // the time to it from the page's clock, as the page writes a release
    expect(marks[1]).toHaveTextContent(/^75% freefrom .+ \(in 3 hr\)$/);
    expect(marks[2]).toHaveTextContent(/^100% freefrom .+ \(in 3 hr\)$/);
    // "Fable" of the page: the preview of what is left for Fable
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(within(section_).getAllByTestId('subscriptions.preview.mark')[0]).toHaveTextContent(
      /^50% freefrom .+ \(in 3 hr\)$/,
    );
    expect(within(section_).getAllByTestId('monitoring.chart.table.row')[2]).toHaveTextContent(/· now15%$/);
    // off: the chart is the course alone, "now" at its right end, without the sentence and the milestones
    fireEvent.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(within(section_).queryByTestId('subscriptions.preview.note')).toBeNull();
    expect(within(section_).queryByTestId('subscriptions.preview.milestones')).toBeNull();
    expect(within(section_).getByTestId('uplot')).not.toHaveAttribute('data-from');
    expect(within(section_).getByTestId('uplot')).not.toHaveAttribute('data-span');
    expect(within(section_).getByTestId('uplot')).toHaveAttribute('data-points', '288');
    // the time axis it shares with the token use below: its first step to the end of its last, the one holding now
    const axis = within(section_).getByTestId('uplot').getAttribute('data-axis')?.split(' ').map(Number);
    expect(axis).toHaveLength(2);
    expect(axis![1]! - axis![0]!).toBe(288 * 300);
  });

  it.each([
    { id: '1h', seconds: 3600, step: 300 },
    { id: '5h', seconds: 18_000, step: 300 },
    { id: '24h', seconds: 86_400, step: 300 },
    { id: '7d', seconds: 7 * 86_400, step: 1800 },
    { id: '30d', seconds: 30 * 86_400, step: 7200 },
    { id: '90d', seconds: 90 * 86_400, step: 21_600 },
  ])('puts "now" in the middle for $id: as much before it as after it', async ({ id, seconds, step }) => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    await within(section_).findByTestId('uplot');
    fireEvent.click(screen.getByTestId(`subscriptions.history.range.${id}`));
    const now = NOW / 1000;
    await waitFor(() =>
      expect(within(section_).getByTestId('uplot')).toHaveAttribute('data-span', `${now - seconds} ${now + seconds}`),
    );
    const chart = within(section_).getByTestId('uplot');
    // the preview runs to the right end of the axis, never beyond it; the course reaches the left end: its first step
    // is the one that holds it
    expect(chart).toHaveAttribute('data-from', String(now));
    expect(chart).toHaveAttribute('data-last', String(now + seconds));
    const first = Number(chart.getAttribute('data-first'));
    expect(first).toBeLessThanOrEqual(now - seconds);
    expect(first + step).toBeGreaterThan(now - seconds);
    // the read asks for the range (its stored course holds the step that holds the left end) and the preview as long as
    // the range
    const query = lastQuery(t);
    expect(query.get('range')).toBe(id);
    expect(query.get('ahead')).toBe(String(seconds));
    // the milestones keep the next 7 days (the hub's `preview`), whatever the range: both marks in 3 hours
    fireEvent.click(within(section_).getByTestId('subscriptions.preview.milestones.toggle'));
    const marks = within(section_).getAllByTestId('subscriptions.preview.mark');
    expect(marks[2]).toHaveTextContent(/^100% freefrom .+ \(in 3 hr\)$/);
  });

  it('gives the chart no new data on a tick of the clock while the preview is off', async () => {
    vi.useFakeTimers({ now: NOW, shouldAdvanceTime: true });
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    await within(section_).findByTestId('uplot');
    fireEvent.click(screen.getByTestId('subscriptions.preview.switch'));
    expect(within(section_).getByTestId('uplot')).not.toHaveAttribute('data-span');
    const before = drawn.length;
    const alone = drawn.at(-1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TICK_MS);
    });
    // the page drew again with the new clock, the chart kept the same course (no `setData`, no reset of its scales)
    expect(drawn.length).toBeGreaterThan(before);
    expect(drawn.slice(before).every((data) => data === alone)).toBe(true);
  });

  it('names no milestones while no line has a figure in the preview', async () => {
    const t = await world(null);
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    expect(await within(section_).findByTestId('uplot')).toHaveAttribute('data-from', String(NOW / 1000));
    expect(within(section_).getByTestId('subscriptions.preview.note')).toBeVisible();
    expect(within(section_).queryByTestId('subscriptions.preview.milestones')).toBeNull();
  });

  it('draws the course alone while the hub gives no preview of the chart', async () => {
    const t = await world();
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body, target) => {
      const found = (await served(body, target)) as { general: object; fable: object };
      return { ...found, general: { ...found.general, ahead: null }, fable: { ...found.fable, ahead: null } };
    });
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    const chart = await within(section_).findByTestId('uplot');
    expect(chart).not.toHaveAttribute('data-from');
    expect(chart).toHaveAttribute('data-points', '288');
    // the milestones of the 7 days stay
    expect(within(section_).getByTestId('subscriptions.preview.milestones')).toBeVisible();
  });

  /** The page with the hub's `held` of the chart's preview (`ahead`; null: the hub gives no chart preview) and of the
   *  7 days of the milestones (`preview`), on its line. */
  async function heldPage(ahead: unknown[] | null, preview: unknown[]): Promise<HTMLElement> {
    const t = await world();
    const served = t.client.routes.get(SUMMARY)!;
    type Line = { held?: unknown };
    type Shown = { preview: { lines: Line[] }; ahead: { lines: Line[] } | null };
    const withHeld = (found: Shown): Shown => ({
      ...found,
      preview: { ...found.preview, lines: found.preview.lines.map((line) => ({ ...line, held: preview })) },
      ahead:
        ahead === null || found.ahead === null
          ? null
          : { ...found.ahead, lines: found.ahead.lines.map((line) => ({ ...line, held: ahead })) },
    });
    t.client.on(SUMMARY, async (body, target) => {
      const found = (await served(body, target)) as { general: Shown; fable: Shown };
      return { ...found, general: withHeld(found.general), fable: withHeld(found.fable) };
    });
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    await within(section_).findByTestId('uplot');
    return section_;
  }

  it('names the subscriptions that do not recover of the chart preview when the two previews differ', async () => {
    // the chart's preview (`ahead`) is the one the chart draws: its sentence, not the one of the milestones' 7 days
    const section_ = await heldPage([{ reason: 'blocked', count: 1 }], [{ reason: 'unknown_release', count: 2 }]);
    expect(within(section_).getByTestId('subscriptions.preview.held')).toHaveTextContent(
      /: 1 refused by the provider \(log in again\)\.$/,
    );
  });

  it('names those of the 7 days while the hub gives no preview of the chart', async () => {
    const section_ = await heldPage(null, [{ reason: 'unknown_release', count: 2 }]);
    expect(within(section_).getByTestId('subscriptions.preview.held')).toHaveTextContent(
      /: 2 not usable without a known end\.$/,
    );
  });

  it('names below the chart, unfolded, the subscriptions of a line that do not recover without an action', async () => {
    const held = [
      { reason: 'blocked', count: 3 },
      { reason: 'unknown_release', count: 1 },
    ];
    const section_ = await heldPage(held, held);
    const note = within(section_).getByTestId('subscriptions.preview.held');
    expect(note).toBeVisible();
    expect(note).toHaveTextContent(
      'DFX Workspace · Claude – not recovering without an action, so not in the preview after “now”: 3 refused by the provider (log in again),' +
        ' 1 not usable without a known end.',
    );
    // switched off, the chart is the course alone and names nothing of the preview
    fireEvent.click(screen.getByTestId('subscriptions.preview.switch'));
    await waitFor(() => expect(within(section_).queryByTestId('subscriptions.preview.held')).toBeNull());
  });

  it('names nothing below the chart while every subscription recovers', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    await within(section_).findByTestId('uplot');
    expect(within(section_).queryByTestId('subscriptions.preview.held')).toBeNull();
  });

  it('names a line that does not recover by its own label, also when it is not the first', () => {
    const found = {
      from: T0,
      to: T0 + 7 * DAY_MS,
      x: [T0, T0 + 7 * DAY_MS],
      lines: new Map([
        ['workspace:claude', [10, 100]],
        ['view:claude', [0, 60]],
      ]),
      milestones: new Map(),
      held: new Map([
        ['workspace:claude', []],
        ['view:claude', [{ reason: 'blocked' as const, count: 2 }]],
      ]),
    };
    render(
      <I18nProvider value={createI18n('de')}>
        <PreviewHeld preview={found} labels={['DFX Workspace · Claude', 'Nur Ansicht · Claude']} />
      </I18nProvider>,
    );
    const items = within(screen.getByTestId('subscriptions.preview.held')).getAllByRole('listitem');
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveAttribute('data-line', 'view:claude');
    expect(items[0]).toHaveTextContent(
      'Nur Ansicht · Claude – ohne Handlung nicht erholbar, darum nach „jetzt“ nicht in der Vorschau: 2 vom Anbieter' +
        ' abgewiesen (neu anmelden).',
    );
  });

  it('says "not within 7 days" for a mark a line does not reach', () => {
    const found = {
      from: T0,
      to: T0 + 7 * DAY_MS,
      x: [T0, T0 + 7 * DAY_MS],
      lines: new Map([['view:claude', [0, 60]]]),
      milestones: new Map([
        [
          'view:claude',
          [
            { mark: 50, at: T0 + 7 * DAY_MS },
            { mark: 75, at: null },
            { mark: 100, at: null },
          ],
        ],
      ]),
      held: new Map(),
    };
    render(
      <I18nProvider value={createI18n('de')}>
        <PreviewMilestones preview={found} labels={['Nur Ansicht · Claude']} now={NOW} />
      </I18nProvider>,
    );
    fireEvent.click(screen.getByTestId('subscriptions.preview.milestones.toggle'));
    const marks = screen.getAllByTestId('subscriptions.preview.mark');
    // from the page's clock, 10 minutes after the start of the preview
    // percentages follow the locale: German sets a space before the sign
    expect(marks[0]).toHaveTextContent(/^50 % freiab .+ \(in 6 Tg\. 23 Std\.\)$/);
    expect(marks[1]).toHaveTextContent('75 % freinicht innerhalb von 7 Tagen');
    expect(screen.getByTestId('subscriptions.preview.milestones')).toHaveTextContent(
      'Wann wieder frei – ohne weiteren Verbrauch',
    );
  });

  it('reads the summary again with the window of a new range, by click and by arrow key, the chart loading meanwhile', async () => {
    const t = await world();
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    await within(section_).findByTestId('uplot');
    const switcher = screen.getByRole('radiogroup');
    expect(
      within(switcher)
        .getAllByRole('radio')
        .map((button) => button.textContent),
    ).toEqual(['1 h', '5 h', '24 h', '7 days', '30 days', '90 days']);
    expect(section_).toHaveAttribute('data-range', '24h');
    let release: () => void = () => undefined;
    const held = new Promise<void>((done) => (release = done));
    const served = t.client.routes.get(SUMMARY)!;
    t.client.on(SUMMARY, async (body, target) => {
      await held;
      return served(body, target);
    });
    fireEvent.click(screen.getByTestId('subscriptions.history.range.1h'));
    await waitFor(() => expect(t.client.of(SUMMARY)).toHaveLength(2));
    expect(lastQuery(t).get('range')).toBe('1h');
    // the course of the new range is not there yet: loading; the list keeps its figures
    expect(within(section_).getByTestId('subscriptions.history.loading')).toHaveTextContent('Loading chart…');
    expect(screen.getByTestId('subscriptions.overview.figure.free')).toHaveTextContent(/54% free$/);
    await act(async () => release());
    expect(await within(section_).findByTestId('uplot')).toBeVisible();
    // the arrow keys: to 5 hours, back past 1 hour to 90 days
    t.client.on(SUMMARY, served);
    fireEvent.keyDown(switcher, { key: 'ArrowRight' });
    expect(section_).toHaveAttribute('data-range', '5h');
    expect(screen.getByTestId('subscriptions.history.range.5h')).toHaveFocus();
    await waitFor(() => expect(lastQuery(t).get('range')).toBe('5h'));
    fireEvent.keyDown(switcher, { key: 'ArrowLeft' });
    fireEvent.keyDown(switcher, { key: 'ArrowLeft' });
    expect(section_).toHaveAttribute('data-range', '90d');
    await waitFor(() => expect(lastQuery(t).get('range')).toBe('90d'));
  });

  it('drops answers that arrive after the page was left', async () => {
    const t = await world();
    page(t);
    await screen.findByTestId('uplot');
    let resolve: (value: unknown) => void = () => undefined;
    t.client.on(SUMMARY, () => new Promise((done) => (resolve = done)));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.30d'));
    await waitFor(() => expect(lastQuery(t).get('range')).toBe('30d'));
    const query = lastQuery(t);
    const errors = vi.spyOn(console, 'error');
    cleanup();
    await act(async () => resolve(answer(NOW, figures(54, query))));
    expect(screen.queryByTestId('subscriptions.history')).toBeNull();
    expect(errors).not.toHaveBeenCalled();
  });
});

describe('the stored course (SUB-COURSE)', () => {
  it('says while the hub computes the course, reads again soon, and names the time of the stored one', async () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setTimeout', 'clearTimeout'], shouldAdvanceTime: true });
    const t = await world();
    const served = t.client.routes.get(SUMMARY)!;
    // the hub's status of the course of the range: none stored yet, then a stored one not current, then a current one
    let status: { range: string; as_of: string | null; current: boolean; failed: boolean } = {
      range: '24h',
      as_of: null,
      current: false,
      failed: false,
    };
    const withoutCourse = (found: unknown) => (found === null ? null : { ...(found as object), history: null });
    t.client.on(SUMMARY, async (body, target) => {
      const found = (await served(body, target)) as Record<string, unknown>;
      const stored =
        status.as_of === null ? { general: withoutCourse(found.general), fable: withoutCourse(found.fable) } : {};
      return { ...found, ...stored, course: status };
    });
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    expect(await within(section_).findByTestId('subscriptions.history.pending')).toHaveTextContent(
      'The course of this range is being computed',
    );
    expect(within(section_).queryByTestId('uplot')).toBeNull();
    // read again after `COURSE_WAIT_MS`, not only with the next minute
    const reads = t.client.of(SUMMARY).length;
    status = { range: '24h', as_of: iso(NOW - 60_000), current: false, failed: false };
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COURSE_WAIT_MS);
    });
    await waitFor(() => expect(t.client.of(SUMMARY).length).toBeGreaterThan(reads));
    const asOf = await within(section_).findByTestId('subscriptions.history.asof');
    expect(within(section_).getByTestId('uplot')).toBeVisible();
    expect(asOf).toHaveAttribute('data-current', 'false');
    expect(asOf).toHaveTextContent(/^Course as of .+ – a newer one is being computed$/);
    // a stored course that is not current is read again only with the minute of the page (the hub's job renews it
    // within minutes), not every `COURSE_WAIT_MS`
    const stale = t.client.of(SUMMARY).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COURSE_WAIT_MS);
    });
    expect(t.client.of(SUMMARY)).toHaveLength(stale);
    status = { range: '24h', as_of: iso(NOW), current: true, failed: false };
    fireEvent.click(screen.getByTestId('subscriptions.history.range.1h'));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.24h'));
    await waitFor(() =>
      expect(within(section_).getByTestId('subscriptions.history.asof')).toHaveAttribute('data-current', 'true'),
    );
    expect(within(section_).getByTestId('subscriptions.history.asof')).toHaveTextContent(/^Course as of [^–]+$/);
    // a current course is read again only with the minute of the page
    const current = t.client.of(SUMMARY).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COURSE_WAIT_MS);
    });
    expect(t.client.of(SUMMARY)).toHaveLength(current);
  });

  it('says when the computation failed and leaves the next read to the minute of the page', async () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setTimeout', 'clearTimeout'], shouldAdvanceTime: true });
    const t = await world();
    const served = t.client.routes.get(SUMMARY)!;
    let status = { range: '24h', as_of: null as string | null, current: false, failed: true };
    t.client.on(SUMMARY, async (body, target) => {
      const found = (await served(body, target)) as Record<string, unknown>;
      const without = (value: unknown) => (value === null ? null : { ...(value as object), history: null });
      const stored = status.as_of === null ? { general: without(found.general), fable: without(found.fable) } : {};
      return { ...found, ...stored, course: status };
    });
    page(t);
    const section_ = await screen.findByTestId('subscriptions.history');
    const failed = await within(section_).findByTestId('subscriptions.history.pending');
    expect(failed).toHaveAttribute('data-failed', 'true');
    expect(failed).toHaveTextContent('The course of this range could not be computed – the hub tries again shortly.');
    // no early read while the hub waits after the failure
    const reads = t.client.of(SUMMARY).length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(COURSE_WAIT_MS);
    });
    expect(t.client.of(SUMMARY)).toHaveLength(reads);
    // an older stored course whose newer one failed: shown with its time and the failure
    status = { range: '24h', as_of: iso(NOW - 3_600_000), current: false, failed: true };
    fireEvent.click(screen.getByTestId('subscriptions.history.range.1h'));
    fireEvent.click(screen.getByTestId('subscriptions.history.range.24h'));
    const asOf = await within(section_).findByTestId('subscriptions.history.asof');
    expect(asOf).toHaveAttribute('data-failed', 'true');
    expect(asOf).toHaveTextContent(
      /^Course as of .+ – a newer one could not be computed, the hub tries again shortly$/,
    );
  });
});
