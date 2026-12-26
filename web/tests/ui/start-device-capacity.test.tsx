// U-WEB-ui-start-device-capacity (ADR-1291): while the hub has `start_device_capacity` on (and the device capacity
// charts), the start page of net free shows under "Model availability" the subscriptions' chart and below it
// "Devices: net free" with the link to the monitoring page, the devices' "Net free over time" (the component, route and
// range switch of the monitoring page) and the two hourly charts of the used device capacity, open; the monitoring page
// shows the hourly charts too, closed until asked for. Off, nothing of it; for an organization the user is no member of
// (no verified log), nothing; a failed read with its reason and "Reload", an hour not computed yet with its sentence.
// The tests set the switches themselves (never the shipped value). uPlot is replaced as in `start-net-free.test.tsx`.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { START_DEVICE_CAPACITY } from '../../src/core/monitoring/start-switch';
import { HubError } from '../../src/core/net/signedFetch';
import { setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import { DEVICE_CAPACITY_CHARTS, START_NET_FREE } from '../../src/core/work/features';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { StartScreen } from '../../src/ui/screens/home/routes';
import { MonitoringScreen } from '../../src/ui/screens/monitoring/MonitoringScreen';
import { credWorld, type CredWorld } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { CAPACITY } from '../core/monitoring/capacity-fixtures';
import { MANY_PEOPLE, PARTLY, PENDING, RUNNER_HOURS } from '../core/monitoring/runner-hours-fixtures';
import { answer, SUMMARY, variant } from '../core/subscriptions/answer';
import { mount } from './chat-world';
import { explained } from './explained';

vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; labels: readonly string[]; formatAxis?: (value: number) => string }) => (
    <p data-testid="uplot" data-axis={props.formatAxis?.(7_200)}>{`${props.title}: ${props.labels.join(', ')}`}</p>
  ),
}));

const NOW = T0 + 10 * 60_000;
const HOURS = 'GET /v1/monitoring/runner-hours';
const CAPACITY_READ = 'GET /v1/monitoring/capacity';

/** A user without a subscription (the start page's empty text); the hub's answers of the device capacity. */
async function world(features: Record<string, boolean>, hours: () => unknown = () => RUNNER_HOURS): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never }));
  t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [] }));
  t.client.on(SUMMARY, () => answer(NOW, variant(NOW, [])));
  t.client.on('GET /v1/me/attention/summary', () => ({ total: null, orgs: [], subscription_requests: 0 }));
  t.client.on(CAPACITY_READ, () => CAPACITY);
  t.client.on(HOURS, hours);
  t.client.on('GET /v1/monitoring/overview', () => ({
    devices: [],
    vms: [],
    sessions: [],
    workvms: [],
    summary: { capacity_low: 0, memory_alarms: 0, unassigned: 0 },
  }));
  return t;
}

const ALL_ON = { [START_NET_FREE]: true, [DEVICE_CAPACITY_CHARTS]: true, [START_DEVICE_CAPACITY]: true };

const PAGES = [
  { path: '/o/:org', element: <StartScreen /> },
  { path: '/o/:org/monitoring', element: <MonitoringScreen /> },
];

/** The start page of the world's organization (the monitoring page's live channel as a double). */
const open = (t: CredWorld, locale: 'en' | 'de' = 'en') =>
  mount(t, PAGES, `/o/${t.org}`, locale, undefined, undefined, { watchMonitoring: () => () => undefined });

beforeEach(async () => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
  await preloadScreens();
});
afterEach(() => vi.useRealTimers());

describe('the device capacity on the start page', () => {
  it('shows both parts under their headings, the devices with their chart, the hourly charts and the link', async () => {
    const t = await world(ALL_ON);
    // the first person is the user, named "you"
    t.client.on(HOURS, () => ({
      ...RUNNER_HOURS,
      people: [{ ...RUNNER_HOURS.people[0], user_id: t.me.id }, RUNNER_HOURS.people[1]],
    }));
    const { router } = open(t, 'de');
    const subscriptions = await screen.findByTestId('home.availability');
    expect(subscriptions).toHaveAccessibleName('Modellverfügbarkeit');
    const devices = await screen.findByTestId('home.devices');
    expect(within(devices).getByTestId('home.devices.heading')).toHaveTextContent('Geräte: netto frei');
    expect(devices).toHaveAccessibleName('Geräte: netto frei');
    // below the subscriptions and the link to the situations, the last part of the page
    expect(subscriptions.compareDocumentPosition(devices) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const situations = screen.getByTestId('home.situations');
    expect(situations.compareDocumentPosition(devices) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // the chart of the monitoring page, open, with its range switch; then the two hourly charts, open
    expect(await within(devices).findByTestId('monitoring.capacity')).toHaveAttribute('data-range', '24h');
    expect(within(devices).queryByTestId('monitoring.capacity.disclosure')).toBeNull();
    // the total explained as the core-weighted average, and as measured headroom, not schedulable capacity
    const capacityChart = await within(within(devices).getByTestId('monitoring.capacity')).findByTestId('uplot');
    expect(explained('monitoring.capacity.info', devices)).toEqual([
      expect.stringContaining('jedes nach seinen CPU-Kernen gewichtet'),
      expect.stringContaining('Das ist gemessener Spielraum, keine planbare Kapazität'),
    ]);
    expect(capacityChart).toHaveTextContent('Netto frei im Verlauf: Alle Geräte (nach Kernen gewichtet)');
    const hours = await within(devices).findByTestId('monitoring.hours');
    await within(hours).findByTestId('monitoring.hours.person');
    for (const split of ['person', 'kind'])
      expect(explained(`monitoring.hours.${split}.info`, hours)).toEqual([
        expect.stringContaining('eine Kernstunde ist ein voll genutzter CPU-Kern während einer Stunde'),
      ]);
    const drawn = within(hours)
      .getAllByTestId('uplot')
      .map((item) => item.textContent);
    expect(drawn).toEqual([
      'Pro Stunde nach Person: du, Name noch nicht bekannt',
      // ADR-1836: the two kinds of test VM apart from the ordinary work VMs
      'Pro Stunde nach Art: Claude-Sessions, Ubuntu-VMs, Test-VM · CI, Test-VM · Testlauf',
    ]);
    // the axis of both in core hours, each label with its unit, so it reads without the data table: 7,200 core
    // seconds are 2 core hours
    expect(
      within(hours)
        .getAllByTestId('uplot')
        .map((item) => item.getAttribute('data-axis')),
    ).toEqual(['2 Kernstunden', '2 Kernstunden']);
    // no figure of its own beside the six of the start page (C14)
    expect(within(hours).queryByTestId('monitoring.hours.figure')).toBeNull();
    expect(within(hours).queryByTestId('monitoring.hours.pending')).toBeNull();
    // the link leads to the monitoring page, where the hourly charts are closed until asked for
    const link = within(devices).getByTestId('home.devices.link');
    expect(link).toHaveAttribute('href', `/o/${t.org}/monitoring`);
    await act(() => router.navigate(`/o/${t.org}/monitoring`));
    const closed = await screen.findByTestId('monitoring.hours.disclosure');
    expect(within(closed).queryByTestId('monitoring.hours')).toBeNull();
    fireEvent.click(within(closed).getByText('Genutzte Gerätekapazität pro Stunde'));
    expect(await within(closed).findByTestId('monitoring.hours')).toBeInTheDocument();
  });

  it('keeps its own range in the address and reads the route again for it', async () => {
    const t = await world(ALL_ON);
    const { router } = open(t);
    const hours = await screen.findByTestId('monitoring.hours');
    await within(hours).findByTestId('monitoring.hours.person');
    expect(t.client.of(HOURS).at(-1)!.target).toContain('range=24h');
    fireEvent.keyDown(within(hours).getByRole('radiogroup', { name: 'Time range' }), { key: 'ArrowRight' });
    await waitFor(() => expect(t.client.of(HOURS).at(-1)!.target).toContain('range=7d'));
    expect(router.state.location.search).toBe('?hours_range=7d');
    expect(hours).toHaveAttribute('data-range', '7d');
    // the chart of the devices keeps its own range
    expect(screen.getByTestId('monitoring.capacity')).toHaveAttribute('data-range', '24h');
  });

  it('names the further people as one part, and an hour not computed yet', async () => {
    const t = await world(ALL_ON, () => MANY_PEOPLE);
    open(t);
    const hours = await screen.findByTestId('monitoring.hours');
    await within(hours).findByTestId('monitoring.hours.person');
    expect(within(hours).getAllByTestId('uplot')[0]).toHaveTextContent(/, 2 further people$/);
    const later = await world(ALL_ON, () => PARTLY);
    open(later);
    expect((await screen.findAllByTestId('monitoring.hours.pending')).at(-1)).toHaveTextContent(
      /^The hours before .+ are still being computed/,
    );
    // the data table names the hub's total of each hour, "–" for the hour without a figure
    const partly = (await screen.findAllByTestId('monitoring.hours.person')).at(-1)!;
    fireEvent.click(within(partly).getByTestId('monitoring.chart.table-toggle'));
    const totals = within(partly).getAllByTestId('monitoring.chart.table.total.value');
    expect(totals).toHaveLength(2);
    // newest first: the hour with a figure, then the one before the bound
    expect(totals[0]).not.toHaveTextContent(/^–$/);
    expect(totals[1]).toHaveTextContent(/^–$/);
  });

  it('says when nothing of the range is computed yet', async () => {
    const t = await world(ALL_ON, () => PENDING);
    open(t);
    expect(await screen.findByTestId('monitoring.hours.pending')).toHaveTextContent(
      'The hours of this range are still being computed and stay empty until then.',
    );
  });

  it('shows a failed read with its reason and reads again on "Reload"', async () => {
    let fail = true;
    const t = await world(ALL_ON, () => {
      if (fail) throw new HubError('unavailable', 503);
      return RUNNER_HOURS;
    });
    open(t);
    const failed = await screen.findByTestId('monitoring.hours.failed');
    expect(failed).toHaveTextContent('The used device capacity per hour could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('monitoring.hours.reload'));
    expect(await screen.findByTestId('monitoring.hours.person')).toBeInTheDocument();
  });

  it('shows nothing of it while the switch is off, or the device capacity charts are', async () => {
    for (const features of [
      { [START_NET_FREE]: true, [DEVICE_CAPACITY_CHARTS]: true },
      { [START_NET_FREE]: true, [START_DEVICE_CAPACITY]: true },
    ]) {
      const t = await world(features);
      const { router } = open(t);
      await screen.findByTestId('home.situations');
      expect(screen.queryByTestId('home.netfree.heading')).toBeNull();
      expect(screen.queryByTestId('home.devices')).toBeNull();
      expect(t.client.of(HOURS)).toHaveLength(0);
      await act(() => router.navigate(`/o/${t.org}/monitoring`));
      await screen.findByTestId('monitoring.screen');
      expect(screen.queryByTestId('monitoring.hours.disclosure') === null).toBe(!features[START_DEVICE_CAPACITY]);
      document.body.innerHTML = '';
    }
  });

  it('shows nothing for an organization the user is not known as a member of', async () => {
    const t = await world(ALL_ON);
    setLog(t.store, t.org, null as never);
    open(t);
    await screen.findByTestId('home.situations');
    expect(screen.getByTestId('home.availability')).toBeInTheDocument();
    expect(screen.queryByTestId('home.devices')).toBeNull();
    expect(t.client.of(HOURS)).toHaveLength(0);
    expect(t.client.of(CAPACITY_READ)).toHaveLength(0);
  });
});
