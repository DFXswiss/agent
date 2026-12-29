// U-WEB-ui-subscriptions (WS-HOURS, ADR-896 section 8): while the hub has `workspace_usage` on and an organization is
// active, the bar chart "Token use per hour" of "My subscriptions" shows the whole workspace – the hub's total of the
// range and the people who used most above the bars with the way to "Who used how much", the bars split per person
// (named, oneself as "you") or, with the switch, per access kind, the hub's total of every hour in the data table –;
// off, or without an active organization, the chart of the subscriptions the page lists as before. Loading, failure
// and reload as that chart. The data come from the fake hub routes (uPlot replaced here, drawn in the browser specs).
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { HOUR_MS, hoursTarget, hoursWindow, zoneMinute } from '../../src/core/subscriptions/hours';
import { historyRange } from '../../src/core/subscriptions/summary';
import { workspaceHoursTarget } from '../../src/core/subscriptions/workspace-hours';
import { WORK_MANAGEMENT, WORKSPACE_USAGE } from '../../src/core/work/features';
import { REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { PEOPLE_PAGE, TokenUseChart, useTokenUse } from '../../src/ui/subscriptions/WorkspaceHoursChart';
import { CONFIG } from '../core/account/hub';
import { credWorld, type CredWorld } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { mount } from './chat-world';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    data: { x: readonly number[]; series: readonly { values: readonly (number | null)[] }[] };
    totals?: { label: string; values: readonly number[] };
    formatAxis?: (value: number) => string;
  }) => (
    <p
      data-testid="uplot"
      data-axis={props.formatAxis?.(2e9)}
      data-points={props.data.x.length}
      data-values={props.data.series.map((series) => series.values.join(',')).join(';')}
      data-totals={props.totals?.values.join(',')}
    >
      {`${props.title}: ${props.labels.join(', ')} | ${props.totals?.label ?? ''}`}
    </p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const iso = (at: number) => new Date(at).toISOString();
const DAY = hoursWindow(historyRange('24h'), NOW, zoneMinute(NOW));
const COUNT = Math.ceil((DAY.until - DAY.since) / HOUR_MS);
const OTHER = '0190f000-0000-7000-8000-0000000000c1';
const ROUTE = (org: string) => `GET /v1/orgs/${org}/usage/hours`;

const zeros = () => Array.from({ length: COUNT }, () => 0);
const at = (values: Record<number, number>) => zeros().map((zero, index) => values[index] ?? zero);

/** The hub's answer: the user 1250 tokens in the first hour on the pool, another member 37 in the third on an own key;
 *  `extra` further people with 1 token each in the last hour on the platform's access. */
function answer(me: string, extra = 0) {
  const people = Array.from({ length: extra }, (_, index) => ({
    user_id: `0190f000-0000-7000-8000-${String(index).padStart(12, '0')}`,
    total: 1,
    tokens: at({ [COUNT - 1]: 1 }),
  }));
  return {
    since: iso(DAY.since),
    until: iso(DAY.until),
    minute: DAY.minute,
    total: 1287 + extra,
    hours: zeros().map((_zero, index) => ({
      start: iso(DAY.since + index * HOUR_MS),
      tokens: ({ 0: 1250, 2: 37 } as Record<number, number>)[index] ?? (index === COUNT - 1 ? extra : 0),
    })),
    people: [
      { user_id: me, total: 1250, tokens: at({ 0: 1250 }) },
      { user_id: OTHER, total: 37, tokens: at({ 2: 37 }) },
      ...people,
    ],
    categories: [
      { category: 'pool', total: 1250, tokens: at({ 0: 1250 }) },
      { category: 'own_key', total: 37, tokens: at({ 2: 37 }) },
      ...(extra > 0 ? [{ category: 'platform', total: extra, tokens: at({ [COUNT - 1]: extra }) }] : []),
    ],
    // beyond four people the hub's sum of all but the first three (the further extra people)
    people_rest: extra > 2 ? { count: extra - 1, total: extra - 1, tokens: at({ [COUNT - 1]: extra - 1 }) } : null,
    categories_rest: null,
  };
}

async function world(on: boolean, org: 'active' | 'none' = 'active'): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  setConfig(t.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: true, [WORKSPACE_USAGE]: on } } as never);
  setActiveOrg(t.store, org === 'active' ? t.org : null);
  t.clock.now = NOW;
  return t;
}

const page = (t: CredWorld) =>
  mount(
    t,
    [{ path: '/subscriptions', element: <TokenUseChart range={historyRange('24h')} onRange={() => undefined} /> }],
    '/subscriptions',
  );

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the token use per hour of the workspace', () => {
  it("shows the hub's total and people above bars per person, and per access with the switch", async () => {
    const t = await world(true);
    t.client.on(ROUTE(t.org), () => answer(t.me.id));
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    expect(section).toHaveAttribute('data-scope', 'workspace');
    await waitFor(() => expect(t.client.of(ROUTE(t.org))[0]?.target).toBe(workspaceHoursTarget(t.org, DAY)));
    expect(await within(section).findByTestId('subscriptions.hours.total')).toHaveTextContent('1.3K');
    const people = within(section).getAllByTestId('subscriptions.hours.person');
    expect(people.map((item) => [item.getAttribute('data-user'), item.textContent])).toEqual([
      [t.me.id, 'You: 1.3K'],
      [OTHER, expect.stringMatching(/: 37$/)],
    ]);
    const link = within(section).getByTestId('subscriptions.hours.people-link');
    expect(link).toHaveAttribute('href', PEOPLE_PAGE);
    expect(link).toHaveTextContent('Who used how much');
    // per person: one series per person in the hub's order with the hub's values, the hub's total of every hour
    const chart = within(section).getByTestId('uplot');
    expect(chart.textContent).toMatch(/^Token use per hour: You, .+ \| Total$/);
    expect(chart).toHaveAttribute('data-points', String(COUNT));
    expect(chart.getAttribute('data-values')).toBe([at({ 0: 1250 }), at({ 2: 37 })].map((v) => v.join(',')).join(';'));
    expect(chart.getAttribute('data-totals')).toBe(at({ 0: 1250, 2: 37 }).join(','));
    expect(within(section).getByTestId('subscriptions.hours.split.person')).toHaveAttribute('aria-pressed', 'true');
    // the data table names the total of every hour
    fireEvent.click(within(section).getByTestId('monitoring.chart.table-toggle'));
    expect(within(section).getByTestId('monitoring.chart.table.total')).toHaveTextContent('Total');
    const totals = within(section).getAllByTestId('monitoring.chart.table.total.value');
    expect(totals.at(-1)).toHaveTextContent('1,250');
    expect(totals.at(-3)).toHaveTextContent('37');
    // per access kind
    fireEvent.click(within(section).getByTestId('subscriptions.hours.split.category'));
    expect(within(section).getByTestId('uplot')).toHaveTextContent(
      "Token use per hour: DFX pool, A member's API key | Total",
    );
    expect(within(section).getByTestId('subscriptions.hours.split.category')).toHaveAttribute('aria-pressed', 'true');
    expect(within(section).getByTestId('subscriptions.hours.split')).toHaveAccessibleName('Split the bars by');
    // and back
    fireEvent.click(within(section).getByTestId('subscriptions.hours.split.person'));
    expect(within(section).getByTestId('uplot').textContent).toMatch(/^Token use per hour: You, /);
    // the (i) explains what is counted
    fireEvent.click(within(section).getByTestId('subscriptions.hours.note'));
    expect(screen.getByTestId('subscriptions.hours.note.text')).toHaveTextContent(
      /the tokens of every session of this workspace, on any subscription or access/,
    );
    expect(screen.getByTestId('subscriptions.hours.note.text')).toHaveTextContent(
      /“Who used how much” counts subscriptions only, in every workspace: API keys and the DFX model access appear only here, as does earlier use of a device's token file/,
    );
    cleanup();
  });

  it('names the first people and leads to all of them on "Who used how much"', async () => {
    const t = await world(true);
    t.client.on(ROUTE(t.org), () => answer(t.me.id, 5));
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(within(section).getAllByTestId('subscriptions.hours.person')).toHaveLength(5));
    // no count of people: "Who used how much" counts subscriptions only, so its people are not the chart's
    expect(within(section).getByTestId('subscriptions.hours.people-link')).toHaveTextContent(/^Who used how much$/);
    // seven people, four colours: the first three and the hub's sum of the other four as one part
    const chart = within(section).getByTestId('uplot');
    expect(chart.textContent).toMatch(/^Token use per hour: You, [^,]+, [^,]+, 4 further people \| Total$/);
    const parts = chart.getAttribute('data-values')!.split(';');
    expect(parts).toHaveLength(4);
    expect(parts[3]!.split(',').map(Number)).toEqual(at({ [COUNT - 1]: 4 }));
    // the value axis in short numbers
    expect(chart).toHaveAttribute('data-axis', '2B');
    cleanup();
  });

  it('names the bars incomplete while the hub still sums hours of the range, and no longer once it did', async () => {
    const t = await world(true);
    t.client.on(ROUTE(t.org), (_body, target) => ({ ...answer(t.me.id), prepared: target !== first }));
    const first = workspaceHoursTarget(t.org, DAY);
    function Switching() {
      const [id, setId] = useState('24h');
      return <TokenUseChart range={historyRange(id)} onRange={setId} />;
    }
    mount(t, [{ path: '/subscriptions', element: <Switching /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(await within(section).findByTestId('subscriptions.hours.incomplete')).toHaveTextContent(
      'The token use is still being added up: older hours may be missing.',
    );
    expect(within(section).getByTestId('uplot')).toBeInTheDocument();
    fireEvent.click(within(section).getByTestId('subscriptions.hours.range.7d'));
    expect(await within(section).findByTestId('uplot')).toBeInTheDocument();
    await waitFor(() => expect(within(section).queryByTestId('subscriptions.hours.incomplete')).toBeNull());
    cleanup();
  });

  it('shows its loading state while the hub makes the figures, and then the bars', async () => {
    const t = await world(true);
    let made = false;
    const none = { total: null, hours: null, people: null, categories: null };
    t.client.on(ROUTE(t.org), () =>
      made ? answer(t.me.id) : { ...answer(t.me.id), ...none, order: { id: 'a'.repeat(22), state: 'waiting' } },
    );
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(t.client.of(ROUTE(t.org)).length).toBeGreaterThan(1));
    expect(t.client.of(ROUTE(t.org))[1]!.target).toBe(`${workspaceHoursTarget(t.org, DAY)}&order=${'a'.repeat(22)}`);
    expect(within(section).getByTestId('subscriptions.hours.loading')).toBeInTheDocument();
    expect(within(section).queryByTestId('uplot')).toBeNull();
    made = true;
    expect(await within(section).findByTestId('uplot')).toBeInTheDocument();
    expect(within(section).queryByTestId('subscriptions.hours.loading')).toBeNull();
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    cleanup();
  });

  it("names the hub's sum of further access kinds as one part", async () => {
    const t = await world(true);
    t.client.on(ROUTE(t.org), () => {
      // six access kinds: the first three and the hub's sum of the other three
      const found = answer(t.me.id);
      const kinds = ['pool', 'shared', 'own_subscription', 'own_key', 'platform', 'unknown'];
      return {
        ...found,
        categories: kinds.map((category, index) => ({
          category,
          total: index === 0 ? 1250 : index === 1 ? 37 : 0,
          tokens: index === 0 ? at({ 0: 1250 }) : index === 1 ? at({ 2: 37 }) : at({}),
        })),
        categories_rest: { count: 3, total: 0, tokens: at({}) },
      };
    });
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    await within(section).findByTestId('uplot');
    fireEvent.click(within(section).getByTestId('subscriptions.hours.split.category'));
    expect(within(section).getByTestId('uplot')).toHaveTextContent(
      "Token use per hour: DFX pool, Shared subscription of a member, A member's own subscription, 3 further kinds of access | Total",
    );
    expect(within(section).getByTestId('uplot').getAttribute('data-values')!.split(';')).toHaveLength(4);
    cleanup();
  });

  it('drops the answer and the failure of a range that was left while its read was open', async () => {
    const t = await world(true);
    const open: { target: string; resolve: () => void; reject: () => void }[] = [];
    t.client.on(
      ROUTE(t.org),
      (_body, target) =>
        new Promise((resolve, reject) => {
          open.push({
            target,
            resolve: () => resolve(answer(t.me.id)),
            reject: () => reject(new HubError('unavailable', 503)),
          });
        }),
    );
    function Switching() {
      const [id, setId] = useState('24h');
      return <TokenUseChart range={historyRange(id)} onRange={setId} />;
    }
    mount(t, [{ path: '/subscriptions', element: <Switching /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(open).toHaveLength(1));
    // the 24 hours still open, the user chooses 7 days and its read answers
    fireEvent.click(within(section).getByTestId('subscriptions.hours.range.7d'));
    await waitFor(() => expect(open).toHaveLength(2));
    expect(open[1]!.target).toBe(workspaceHoursTarget(t.org, hoursWindow(historyRange('7d'), NOW, zoneMinute(NOW))));
    await act(async () => open[1]!.resolve());
    expect(await within(section).findByTestId('uplot')).toBeInTheDocument();
    // the late answer of the 24 hours replaces nothing, its late failure shows nothing
    await act(async () => open[0]!.resolve());
    expect(within(section).getByTestId('uplot')).toBeInTheDocument();
    expect(within(section).queryByTestId('subscriptions.hours.loading')).toBeNull();
    fireEvent.click(within(section).getByTestId('subscriptions.hours.range.30d'));
    await waitFor(() => expect(open).toHaveLength(3));
    fireEvent.click(within(section).getByTestId('subscriptions.hours.range.7d'));
    await waitFor(() => expect(open).toHaveLength(4));
    await act(async () => open[3]!.resolve());
    expect(await within(section).findByTestId('uplot')).toBeInTheDocument();
    await act(async () => open[2]!.reject());
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    cleanup();
  });

  it('drops an answer that arrives after the chart was left, and reads again every refresh', async () => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await world(true);
    const answers: { resolve: () => void; reject: () => void }[] = [];
    t.client.on(
      ROUTE(t.org),
      () =>
        new Promise((resolve, reject) => {
          answers.push({
            resolve: () => resolve(answer(t.me.id)),
            reject: () => reject(new HubError('unavailable', 503)),
          });
        }),
    );
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(answers).toHaveLength(1));
    // every REFRESH_MS a further read
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(answers).toHaveLength(2));
    await act(async () => answers[1]!.resolve());
    expect(await within(section).findByTestId('uplot')).toBeInTheDocument();
    // left while two reads are open: neither their answer nor their failure changes anything, no read follows
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(answers).toHaveLength(3));
    cleanup();
    await act(async () => {
      answers[0]!.resolve();
      answers[2]!.reject();
    });
    act(() => vi.advanceTimersByTime(3 * REFRESH_MS));
    expect(answers).toHaveLength(3);
    expect(t.client.of(ROUTE(t.org))).toHaveLength(3);
  });

  it.each(['result', 'failure'])('keeps the newer bars when the %s of the read before comes later', async (late) => {
    vi.useFakeTimers({ now: NOW, toFake: ['Date', 'setInterval', 'clearInterval'] });
    const t = await world(true);
    const open: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
    t.client.on(ROUTE(t.org), () => new Promise((resolve, reject) => open.push({ resolve, reject })));
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    await waitFor(() => expect(open).toHaveLength(1));
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(open).toHaveLength(2));
    await act(async () => open[1]!.resolve({ ...answer(t.me.id), total: 5_000_000 }));
    expect(await within(section).findByTestId('subscriptions.hours.total')).toHaveTextContent('5M');
    await act(async () =>
      late === 'result' ? open[0]!.resolve(answer(t.me.id)) : open[0]!.reject(new HubError('unavailable', 503)),
    );
    expect(within(section).getByTestId('subscriptions.hours.total')).toHaveTextContent('5M');
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    // the next refresh fails, with a refusal that is not asked again (`ordered`), and the one after it recovers
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(open).toHaveLength(3));
    await act(async () => open[2]!.reject(new HubError('forbidden', 403)));
    expect(within(section).getByTestId('subscriptions.hours.failed')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(open).toHaveLength(4));
    await act(async () => open[3]!.resolve(answer(t.me.id)));
    expect(within(section).getByTestId('subscriptions.hours.total')).toHaveTextContent('1.3K');
    expect(within(section).queryByTestId('subscriptions.hours.failed')).toBeNull();
    cleanup();
  });

  it('shows the empty state of a range without use, the failure and the reload', async () => {
    const t = await world(true);
    let fail = true;
    let release = () => undefined as void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(ROUTE(t.org), async () => {
      await gate;
      // a refusal, which the read does not ask again (`ordered`)
      if (fail) throw new HubError('forbidden', 403);
      const hours = answer(t.me.id).hours.map((hour) => ({ ...hour, tokens: 0 }));
      return { ...answer(t.me.id), total: 0, people: [], categories: [], hours };
    });
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    expect(within(section).getByTestId('subscriptions.hours.loading')).toBeInTheDocument();
    release();
    expect(await within(section).findByTestId('subscriptions.hours.failed')).toHaveAttribute('data-code', 'forbidden');
    fail = false;
    fireEvent.click(within(section).getByTestId('subscriptions.hours.reload'));
    expect(await within(section).findByTestId('monitoring.chart.empty')).toBeInTheDocument();
    expect(within(section).getByTestId('subscriptions.hours.total')).toHaveTextContent('0');
    expect(within(section).queryAllByTestId('subscriptions.hours.person')).toEqual([]);
    expect(within(section).getByTestId('subscriptions.hours.people-link')).toHaveTextContent('Who used how much');
    cleanup();
  });

  it('shows neither the hours nor the failure of the organization before while the next one is read', async () => {
    const t = await world(true);
    const other = '0190f000-0000-7000-8000-0000000000f1';
    let fail = false;
    t.client.on(ROUTE(t.org), () => {
      // a refusal, which the read does not ask again (`ordered`)
      if (fail) throw new HubError('forbidden', 403);
      return answer(t.me.id);
    });
    t.client.on(ROUTE(other), () => new Promise(() => undefined));
    page(t);
    const shown = () => within(screen.getByTestId('subscriptions.hours'));
    expect(await screen.findByTestId('subscriptions.hours.total')).toHaveTextContent('1.3K');
    act(() => setActiveOrg(t.store, other));
    await waitFor(() => expect(t.client.of(ROUTE(other))).toHaveLength(1));
    expect(shown().queryByTestId('subscriptions.hours.total')).toBeNull();
    expect(shown().getByTestId('subscriptions.hours.loading')).toBeInTheDocument();
    fail = true;
    act(() => setActiveOrg(t.store, t.org));
    expect(await screen.findByTestId('subscriptions.hours.failed')).toHaveAttribute('data-code', 'forbidden');
    act(() => setActiveOrg(t.store, other));
    expect(shown().queryByTestId('subscriptions.hours.failed')).toBeNull();
    expect(shown().getByTestId('subscriptions.hours.loading')).toBeInTheDocument();
    cleanup();
  });

  it('is the chart of the listed subscriptions while the hub has the feature off or no organization is active', async () => {
    for (const [on, org] of [
      [false, 'active'],
      [true, 'none'],
    ] as const) {
      const t = await world(on, org);
      t.client.on('GET /v1/me/subscriptions/usage/hours', () => ({
        since: iso(DAY.since),
        until: iso(DAY.until),
        minute: DAY.minute,
        hours: zeros().map((_zero, index) => ({ start: iso(DAY.since + index * HOUR_MS), tokens: 0 })),
        lines: [],
      }));
      page(t);
      const section = await screen.findByTestId('subscriptions.hours');
      expect(section).not.toHaveAttribute('data-scope');
      await waitFor(() =>
        expect(t.client.of('GET /v1/me/subscriptions/usage/hours')[0]?.target).toBe(hoursTarget(DAY)),
      );
      expect(t.client.of(ROUTE(t.org))).toEqual([]);
      cleanup();
    }
  });

  it("shows the hours its page read with the list (useTokenUse): the workspace's, never also the subscriptions'", async () => {
    const t = await world(true);
    t.client.on(ROUTE(t.org), () => answer(t.me.id));
    const range = historyRange('24h');
    function Page() {
      const use = useTokenUse(range);
      return <TokenUseChart range={range} onRange={() => undefined} hours={use.hours} workspace={use.workspace} />;
    }
    mount(t, [{ path: '/subscriptions', element: <Page /> }], '/subscriptions');
    const section = await screen.findByTestId('subscriptions.hours');
    expect(section).toHaveAttribute('data-scope', 'workspace');
    expect(await within(section).findByTestId('subscriptions.hours.total')).toHaveTextContent('1.3K');
    // one read of the page, none of the chart itself and none of the listed subscriptions' hours
    expect(t.client.of(ROUTE(t.org))).toHaveLength(1);
    expect(t.client.of('GET /v1/me/subscriptions/usage/hours')).toEqual([]);
    cleanup();
  });
});
