// U-WEB-ui-subscriptions (WS-HOURS, ADR-896 section 8): while the hub has `workspace_usage` on and an organization is
// active, the bar chart "Token use per hour" of "My subscriptions" shows the whole workspace – the hub's total of the
// range and the people who used most above the bars with the way to "Who used how much", the bars split per person
// (named, oneself as "you") or, with the switch, per access kind, the hub's total of every hour in the data table –;
// off, or without an active organization, the chart of the subscriptions the page lists as before. Loading, failure
// and reload as that chart. The data come from the fake hub routes (uPlot replaced here, drawn in the browser specs).
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { HOUR_MS, hoursTarget, hoursWindow, zoneMinute } from '../../src/core/subscriptions/hours';
import { historyRange } from '../../src/core/subscriptions/summary';
import { workspaceHoursTarget } from '../../src/core/subscriptions/workspace-hours';
import { WORK_MANAGEMENT, WORKSPACE_USAGE } from '../../src/core/work/features';
import { PEOPLE_PAGE, TokenUseChart } from '../../src/ui/subscriptions/WorkspaceHoursChart';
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
  }) => (
    <p
      data-testid="uplot"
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
    expect(within(section).getByTestId('uplot')).toHaveTextContent("Token use per hour: DFX pool, A member's API key | Total");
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
      /“Who used how much” counts subscriptions only, in every workspace: API keys, the DFX model access and token files appear only here/,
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
      if (fail) throw new HubError('unavailable', 503);
      const hours = answer(t.me.id).hours.map((hour) => ({ ...hour, tokens: 0 }));
      return { ...answer(t.me.id), total: 0, people: [], categories: [], hours };
    });
    page(t);
    const section = await screen.findByTestId('subscriptions.hours');
    expect(within(section).getByTestId('subscriptions.hours.loading')).toBeInTheDocument();
    release();
    expect(await within(section).findByTestId('subscriptions.hours.failed')).toHaveAttribute(
      'data-code',
      'unavailable',
    );
    fail = false;
    fireEvent.click(within(section).getByTestId('subscriptions.hours.reload'));
    expect(await within(section).findByTestId('monitoring.chart.empty')).toBeInTheDocument();
    expect(within(section).getByTestId('subscriptions.hours.total')).toHaveTextContent('0');
    expect(within(section).queryAllByTestId('subscriptions.hours.person')).toEqual([]);
    expect(within(section).getByTestId('subscriptions.hours.people-link')).toHaveTextContent('Who used how much');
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
});
