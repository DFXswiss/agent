// U-WEB-ui-start-net-free (06-web.md section 4.0, ADR-1189): the start page `/o/:org` while the hub has the switch
// `start_net_free` on – the figure "Net free (DFX Workspace)" and the chart "Net free over time" exactly as "My
// subscriptions" shows them, from the same hub answer and the same reads, and nothing else; the link to "My
// subscriptions"; a user without a subscription, a failed read with "Reload", the loading state and a locked session
// as on "My subscriptions"; off, the route shows the situation view of before. The tests set the switch themselves
// (never the shipped value). uPlot is replaced here as in `subscription-history.test.tsx`.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { START_NET_FREE } from '../../src/core/work/features';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { StartScreen } from '../../src/ui/screens/home/routes';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { account, answer, figure, headline, iso, part, section, SUMMARY, variant } from '../core/subscriptions/answer';
import { mount } from './chat-world';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; labels: readonly string[] }) => (
    <p data-testid="uplot">{`${props.title}: ${props.labels.join(', ')}`}</p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const SUB = '0190f000-0000-7000-8000-000000000601';
const LIST = 'GET /v1/me/subscriptions';

/** The course the hub gives for the window asked for: every step, the newest two measured. */
const course = (target: string, free: number) => {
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
        values: x.map((_, index) => [30, free][index - x.length + 2] ?? null),
      },
    ],
  };
};

/** The figures of the one subscription: net 8.1 % free (for Fable 15 %), its course for the window asked for. */
const figures = (free: number, target: string, withHeadline = true) =>
  variant(NOW, [account(SUB, { measured_at: iso(NOW - 5 * 60_000), state: 'usable', figure: figure(free, true) })], {
    sections: [
      section('workspace', [part(SUB, free)], {
        ...(withHeadline && { headline: headline(free, 1, NOW - 5 * 60_000) }),
        counted: 1,
        usable: 1,
      }),
    ],
    history: course(target, free),
  });

/** A user with one subscription of their own; the hub's summary as `figures` gives it. */
async function world(options: { headline?: boolean; on?: boolean } = {}): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  switchTo(t, options.on ?? true);
  t.client.on(LIST, () => ({
    subscriptions: [
      {
        id: SUB,
        owner_id: t.me.id,
        primary: false,
        version: 1,
        epoch: 1,
        created_at: iso(NOW),
        updated_at: iso(NOW),
        reading: null,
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
  t.client.on(SUMMARY, (_body, target) =>
    answer(NOW, figures(8.1, target, options.headline ?? true), figures(15, target, options.headline ?? true)),
  );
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
  it('shows the figure and the chart of "My subscriptions" from the same hub answer, in German, and nothing else', async () => {
    const t = await world();
    const { router } = start(t, 'de');
    const page = await screen.findByTestId('home.netfree');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Start$/);
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
    const free = await screen.findByTestId('home.netfree.overview.figure.free');
    expect(free).toHaveTextContent('Netto frei (DFX Workspace)8,1 %');
    // one figure, then the chart: the summary of the page
    expect(screen.getByTestId('home.netfree.overview.figures').children).toHaveLength(1);
    const chart = screen.getByTestId('home.netfree.chart');
    // the chart is the one region of that name; the section around it takes no second name
    expect(chart).toContainElement(await screen.findByRole('region', { name: 'Netto frei im Verlauf' }));
    expect(chart).not.toHaveAttribute('aria-label');
    expect(free.compareDocumentPosition(chart) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(await within(chart).findByTestId('uplot')).toHaveTextContent(
      'Netto frei im Verlauf: DFX Workspace · Claude',
    );
    // the general variant, no switch "Fable", no token use, no list, no task, no composer
    expect(screen.queryByTestId('subscriptions.fable')).toBeNull();
    expect(screen.queryByTestId('subscriptions.hours')).toBeNull();
    expect(screen.queryByTestId('subscriptions.rows')).toBeNull();
    for (const gone of ['overview', 'home.new', 'attention.compose', 'agents.switch', 'home.subscriptions'])
      expect(screen.queryByTestId(gone)).toBeNull();
    expect(page.querySelectorAll('a')).toHaveLength(1);
    // the one link: to "My subscriptions", whose figure is the same text of the same answer
    const link = screen.getByTestId('home.netfree.subscriptions');
    expect(link).toHaveTextContent('Zu deinen KI-Abos');
    const shown = free.textContent;
    fireEvent.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe('/subscriptions'));
    // the same characters, the narrow space of the locale included
    expect((await screen.findByTestId('subscriptions.overview.figure.free')).textContent).toBe(shown);
    // the reads of "My subscriptions": the list and the summary, no other route
    const reads = t.client.calls.map((call) => call.target.split('?')[0]!);
    expect(reads.filter((read) => read.startsWith('/v1/orgs/') || read.includes('/attention'))).toEqual([]);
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
    // the data table with the exact values, opened by its control
    fireEvent.click(within(chart).getByTestId('subscriptions.preview.switch'));
    expect(within(chart).queryByTestId('subscriptions.preview.note')).toBeNull();
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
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

  it('shows a user without a subscription the empty text of "My subscriptions", and the link', async () => {
    const t = await world();
    t.client.on(LIST, () => ({ subscriptions: [] }));
    t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
    start(t);
    expect(await screen.findByTestId('home.netfree.empty')).toHaveTextContent(
      'No subscription yet. Add one and the platform logs it in and measures it for you.',
    );
    expect(screen.queryByTestId('home.netfree.overview')).toBeNull();
    expect(screen.queryByTestId('home.netfree.chart')).toBeNull();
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

describe('the switch of the start page', () => {
  it('shows the situation view of before while the hub has it off, and follows the hub', async () => {
    const t = await world({ on: false });
    start(t);
    expect(await screen.findByTestId('home.screen')).toBeInTheDocument();
    expect(screen.queryByTestId('home.netfree')).toBeNull();
    act(() => switchTo(t, true));
    expect(await screen.findByTestId('home.netfree')).toBeInTheDocument();
    expect(screen.queryByTestId('home.screen')).toBeNull();
  });
});
