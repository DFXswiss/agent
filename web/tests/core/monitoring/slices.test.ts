// U-WEB-monitoring-slices: the `monitoring` slice (overview, live samples, series by range, the VM of a session from
// `session` frames) and the `audit` slice (pages of the hub's filters and time window, verification) against a
// scripted signed client.
import { describe, expect, it, vi } from 'vitest';
import { NO_FILTERS } from '../../../src/core/monitoring/audit';
import { jobEntry, loadJob } from '../../../src/core/monitoring/job';
import { entitiesOf } from '../../../src/core/monitoring/overview';
import { CHARTS, seriesKey } from '../../../src/core/monitoring/series';
import { applyFrame } from '../../../src/core/net/frames';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setActiveOrg } from '../../../src/core/store/slices/session';
import { auditView, loadAudit, verifyAudit, verifyState, viewKey } from '../../../src/core/store/slices/audit';
import { dropSeries, loadChart, loadSeries, pollCharts, selectChart } from '../../../src/core/monitoring/charts';
import { frames, loadOverview, orgMonitoring, showEntities } from '../../../src/core/store/slices/monitoring';
import { FakeClient, sessionRow } from '../tasks/world';
import { auditRow, DEV, iso, jobBody, ORG, overviewBody, S1, S2, sample, T0, TASK, WG } from './fixtures';

/** The window the hub answers with a series (`from`, `to`, `step`, `rollup`). */
const WINDOW = { from: iso(T0 - 900_000), to: iso(T0), step: 15, rollup: false };
const HUB_WINDOW = { from: T0 - 900_000, to: T0, step: 15, rollup: false };

function setup() {
  const store = createStore();
  const client = new FakeClient();
  const clock = { now: T0 };
  return { store, client, clock, context: { store, client, now: () => clock.now } };
}

/** A promise with its resolve function (to hold a request open). */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => (resolve = done));
  return { promise, resolve };
}

describe('monitoring slice', () => {
  it('brings the live samples to the loaded unassigned entries of the open page', () => {
    const t = setup();
    const entities = entitiesOf(overviewBody());
    const shown = () => t.store.getState().monitoring.shown;
    const live = (ts: number) => ({ samples: [{ entity_kind: 'session', entity_id: S1, sample: sample(ts) }] });
    const newest = () => shown()!.entities.sessions.find((item) => item.session_id === S1)!.latest!.ts;
    setActiveOrg(t.store, ORG);
    // closed: a frame changes nothing, nor does closing it again
    frames.metrics(t.store, live(T0 + 5000));
    expect(shown()).toBeNull();
    const closed = t.store.getState().monitoring;
    showEntities(t.store, ORG, null);
    expect(t.store.getState().monitoring).toBe(closed);
    showEntities(t.store, ORG, entities);
    expect(shown()).toEqual({ org: ORG, entities });
    frames.metrics(t.store, live(T0 + 30_000));
    expect(newest()).toBe(iso(T0 + 30_000));
    // an older sample changes nothing; a read keeps the newer live one
    const before = shown();
    frames.metrics(t.store, live(T0 - 60_000));
    expect(shown()).toBe(before);
    showEntities(t.store, ORG, entities);
    expect(newest()).toBe(iso(T0 + 30_000));
    // another organization starts with what it read, and takes no frame of this one
    showEntities(t.store, 'org-2', entities);
    expect(shown()).toEqual({ org: 'org-2', entities });
    frames.metrics(t.store, live(T0 + 60_000));
    expect(shown()!.entities).toBe(entities);
    showEntities(t.store, 'org-2', null);
    expect(shown()).toBeNull();
  });

  it('loads the overview and keeps it visible while reloading', async () => {
    const t = setup();
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toMatchObject({ status: 'loading', overview: null });
    t.client.on('GET /v1/monitoring/overview', () => overviewBody());
    await loadOverview(t.context, ORG);
    expect(t.client.calls[0]!.target).toBe(`/v1/monitoring/overview?org=${ORG}`);
    const loaded = orgMonitoring(t.store.getState().monitoring, ORG);
    expect(loaded).toMatchObject({ status: 'ready', code: null, loadedAt: T0, unknown: false });
    const gate = deferred<unknown>();
    t.client.on('GET /v1/monitoring/overview', () => gate.promise);
    const reload = loadOverview(t.context, ORG);
    expect(orgMonitoring(t.store.getState().monitoring, ORG).status).toBe('ready');
    gate.resolve(null);
    await reload;
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toMatchObject({
      status: 'error',
      code: 'unavailable',
      overview: loaded.overview,
    });
  });

  it('drops answers that arrive after a sign-out', async () => {
    const t = setup();
    const ok = deferred<unknown>();
    t.client.on('GET /v1/monitoring/overview', () => ok.promise);
    const first = loadOverview(t.context, ORG);
    t.store.reset();
    ok.resolve(overviewBody());
    await first;
    expect(t.store.getState().monitoring.orgs).toEqual({});
    const failing = deferred<unknown>();
    t.client.on('GET /v1/monitoring/overview', () => failing.promise);
    const second = loadOverview(t.context, ORG);
    t.store.reset();
    failing.resolve(Promise.reject(new HubError('not_found', 404)));
    await second;
    expect(t.store.getState().monitoring.orgs).toEqual({});
  });

  it('applies metrics frames to the active org and asks for unknown entities once', async () => {
    const t = setup();
    let body: unknown = overviewBody();
    t.client.on('GET /v1/monitoring/overview', () => body);
    await loadOverview(t.context, ORG);
    const frame = (kind: string, id: string, ts: number) => ({
      samples: [{ entity_kind: kind, entity_id: id, sample: sample(ts) }],
    });
    // no active org, or an empty frame: nothing changes
    const before = t.store.getState().monitoring;
    frames.metrics(t.store, frame('device', DEV, T0 + 15_000));
    setActiveOrg(t.store, ORG);
    frames.metrics(t.store, { samples: [] });
    frames.metrics(t.store, frame('device', DEV, T0));
    expect(t.store.getState().monitoring).toBe(before);
    frames.metrics(t.store, frame('device', DEV, T0 + 15_000));
    expect(orgMonitoring(t.store.getState().monitoring, ORG).overview!.devices[0]!.latest!.ts).toBe(iso(T0 + 15_000));
    expect(orgMonitoring(t.store.getState().monitoring, ORG).unknown).toBe(false);
    // the active org's overview not loaded yet
    setActiveOrg(t.store, 'other');
    const unloaded = t.store.getState().monitoring;
    frames.metrics(t.store, frame('device', DEV, T0 + 30_000));
    expect(t.store.getState().monitoring).toBe(unloaded);
    setActiveOrg(t.store, ORG);
    // unknown entities are pending until a read; one the read still does not list is skipped from then on
    frames.metrics(t.store, frame('vm', 'vm-0000000f', T0));
    frames.metrics(t.store, frame('vm', 'vm-0000000f', T0));
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toMatchObject({
      unknown: true,
      pending: ['vm vm-0000000f'],
    });
    const gate = deferred<unknown>();
    t.client.on('GET /v1/monitoring/overview', () => gate.promise);
    const reading = loadOverview(t.context, ORG);
    frames.metrics(t.store, frame('session', 'new', T0));
    gate.resolve(body);
    await reading;
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toMatchObject({
      unknown: true,
      pending: ['session new'],
      skip: ['vm vm-0000000f'],
    });
    const skipped = t.store.getState().monitoring;
    frames.metrics(t.store, frame('vm', 'vm-0000000f', T0));
    expect(t.store.getState().monitoring).toBe(skipped);
    // the next read lists the new session: nothing pending
    const listed = overviewBody();
    body = { ...listed, sessions: [...listed.sessions, { ...listed.sessions[1], session_id: 'new' }] };
    t.client.on('GET /v1/monitoring/overview', () => body);
    await loadOverview(t.context, ORG);
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toMatchObject({ unknown: false, pending: [] });
  });

  it('applies only the newest of overlapping reads', async () => {
    const t = setup();
    const slow = deferred<unknown>();
    const answers = [() => slow.promise, () => overviewBody()];
    t.client.on('GET /v1/monitoring/overview', () => answers.shift()!());
    const first = loadOverview(t.context, ORG);
    await loadOverview(t.context, ORG);
    const newest = orgMonitoring(t.store.getState().monitoring, ORG);
    slow.resolve({ devices: [], vms: [], sessions: [] });
    await first;
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toBe(newest);
    const failing = deferred<unknown>();
    answers.push(
      () => failing.promise,
      () => overviewBody(),
    );
    const late = loadOverview(t.context, ORG);
    await loadOverview(t.context, ORG);
    const kept = orgMonitoring(t.store.getState().monitoring, ORG);
    failing.resolve(Promise.reject(new HubError('unavailable', 503)));
    await late;
    expect(orgMonitoring(t.store.getState().monitoring, ORG)).toBe(kept);
  });

  it('loads a series once and again after a failure, and prunes others', async () => {
    const t = setup();
    const request = { kind: 'device' as const, id: DEV, metric: 'cpu_ratio' as const, range: '15m' };
    const key = seriesKey(request);
    t.client.on('GET /v1/monitoring/series', () => {
      throw new HubError('request_invalid', 400);
    });
    await loadSeries(t.context, request);
    expect(t.store.getState().monitoring.series[key]).toEqual({
      status: 'error',
      code: 'request_invalid',
      points: [],
      window: null,
    });
    expect(t.client.calls[0]!.target).toContain('range=15m');
    t.client.on('GET /v1/monitoring/series', () => ({ points: [[iso(T0), 0.5]], ...WINDOW }));
    await loadSeries(t.context, request);
    expect(t.store.getState().monitoring.series[key]).toEqual({
      status: 'ready',
      code: null,
      points: [[T0, 0.5]],
      window: HUB_WINDOW,
    });
    await loadSeries(t.context, request);
    expect(t.client.of('GET /v1/monitoring/series')).toHaveLength(2);
    // an open chart reads again (`again`): its range is relative to now (owner rule 2026-12-10); the loaded points stay
    // shown while the re-read runs, a second re-read waits for it, and the answer replaces them
    const gate = deferred<unknown>();
    t.client.on('GET /v1/monitoring/series', () => gate.promise);
    const again = loadSeries(t.context, request, null, true);
    expect(loadSeries(t.context, request, null, true)).toBe(again);
    expect(t.store.getState().monitoring.series[key]).toMatchObject({ status: 'ready', points: [[T0, 0.5]] });
    gate.resolve({ points: [[iso(T0 + 60_000), 0.7]], ...WINDOW });
    await again;
    expect(t.store.getState().monitoring.series[key]).toMatchObject({ status: 'ready', points: [[T0 + 60_000, 0.7]] });
    expect(t.client.of('GET /v1/monitoring/series')).toHaveLength(3);
    // a failed re-read shows its failure, never the earlier points as if they were current
    t.client.on('GET /v1/monitoring/series', () => {
      throw new HubError('unavailable', 503);
    });
    await loadSeries(t.context, request, null, true);
    expect(t.store.getState().monitoring.series[key]).toMatchObject({ status: 'error', points: [] });
    t.client.on('GET /v1/monitoring/series', () => ({ points: [[iso(T0), 0.5]], ...WINDOW }));
    await loadSeries(t.context, request);
    const before = t.store.getState().monitoring;
    dropSeries(t.store, ['other']);
    expect(t.store.getState().monitoring).toBe(before);
    dropSeries(t.store, [key]);
    expect(t.store.getState().monitoring.series).toEqual({});
  });

  it('does not store the answer of a series dropped while it loaded', async () => {
    const t = setup();
    const request = { kind: 'device' as const, id: DEV, metric: 'cpu_ratio' as const, range: '6h' };
    for (const answer of [Promise.resolve({ points: [], ...WINDOW }), Promise.reject(new HubError('not_found', 404))]) {
      const gate = deferred<unknown>();
      t.client.on('GET /v1/monitoring/series', () => gate.promise);
      const loading = loadSeries(t.context, request);
      dropSeries(t.store, [seriesKey(request)]);
      gate.resolve(answer);
      await loading;
      expect(t.store.getState().monitoring.series).toEqual({});
    }
  });

  it('does not load a series twice at once and drops late answers', async () => {
    const t = setup();
    const request = { kind: 'vm' as const, id: 'vm-1', metric: 'net_rx_rate' as const, range: '1h' };
    const gate = deferred<unknown>();
    t.client.on('GET /v1/monitoring/series', () => gate.promise);
    const first = loadSeries(t.context, request);
    // a second load of the key waits for the read in flight
    expect(loadSeries(t.context, request)).toBe(first);
    expect(t.client.calls).toHaveLength(1);
    t.store.reset();
    gate.resolve({ points: [], ...WINDOW });
    await first;
    expect(t.store.getState().monitoring.series).toEqual({});
    const failing = deferred<unknown>();
    t.client.on('GET /v1/monitoring/series', () => failing.promise);
    const second = loadSeries(t.context, request);
    t.store.reset();
    failing.resolve(Promise.reject(new Error('down')));
    await second;
    expect(t.store.getState().monitoring.series).toEqual({});
  });

  it('reads a job memory timeline once, notes a missing one and reads it and a failed one again', async () => {
    const t = setup();
    const job = () => jobEntry(t.store.getState().monitoring, 'tr-0123456789ab');
    expect(job()).toEqual({ status: 'loading', code: null, timeline: null });
    t.client.on('GET /v1/monitoring/job', () => {
      throw new HubError('unavailable', 503);
    });
    await loadJob(t.context, 'tr-0123456789ab');
    expect(job()).toEqual({ status: 'error', code: 'unavailable', timeline: null });
    t.client.on('GET /v1/monitoring/job', () => jobBody());
    await loadJob(t.context, 'tr-0123456789ab');
    expect(t.client.calls.at(-1)!.target).toBe('/v1/monitoring/job?id=tr-0123456789ab');
    expect(job()).toMatchObject({ status: 'ready', code: null, timeline: { job_id: 'tr-0123456789ab' } });
    await loadJob(t.context, 'tr-0123456789ab');
    expect(t.client.of('GET /v1/monitoring/job')).toHaveLength(2);
    // no timeline (404): noted, and read again on the next call - the runner hands it over seconds after the end
    t.client.on('GET /v1/monitoring/job', () => {
      throw new HubError('not_found', 404);
    });
    await loadJob(t.context, 'j-0123456789ab');
    expect(jobEntry(t.store.getState().monitoring, 'j-0123456789ab')).toEqual({
      status: 'missing',
      code: null,
      timeline: null,
    });
    t.client.on('GET /v1/monitoring/job', () => jobBody({ job_id: 'j-0123456789ab', run_id: null }));
    await loadJob(t.context, 'j-0123456789ab');
    expect(jobEntry(t.store.getState().monitoring, 'j-0123456789ab')).toMatchObject({ status: 'ready' });
    expect(t.client.of('GET /v1/monitoring/job')).toHaveLength(4);
  });

  it('notes a malformed job timeline as a failed read', async () => {
    const t = setup();
    t.client.on('GET /v1/monitoring/job', () => jobBody({ oom_killed: 'yes' }));
    await loadJob(t.context, 'tr-0123456789ab');
    expect(jobEntry(t.store.getState().monitoring, 'tr-0123456789ab')).toEqual({
      status: 'error',
      code: 'unavailable',
      timeline: null,
    });
  });

  it('does not read a job timeline twice at once and drops answers after a reset', async () => {
    const t = setup();
    for (const answer of [Promise.resolve(jobBody()), Promise.reject(new HubError('not_found', 404))]) {
      const gate = deferred<unknown>();
      t.client.on('GET /v1/monitoring/job', () => gate.promise);
      const first = loadJob(t.context, 'tr-0123456789ab');
      await loadJob(t.context, 'tr-0123456789ab');
      t.store.reset();
      gate.resolve(answer);
      await first;
      expect(t.store.getState().monitoring.jobs).toEqual({});
    }
    expect(t.client.of('GET /v1/monitoring/job')).toHaveLength(2);
  });

  it('selects a chart: loading, failed, or the aligned data, stable while the series stay', async () => {
    const t = setup();
    const memory = CHARTS.find((chart) => chart.id === 'memory')!;
    const requests = memory.metrics.map((metric) => ({ kind: 'vm' as const, id: 'vm-1', metric, range: '15m' }));
    const select = selectChart(memory, requests);
    expect(select(t.store.getState())).toEqual({ status: 'loading', code: null, data: null, window: null });
    t.client.on('GET /v1/monitoring/series', (_body, target) => {
      if (target.includes('mem_limit_bytes')) throw new HubError('not_found', 404);
      return { points: [[iso(T0), 5]], ...WINDOW };
    });
    await loadSeries(t.context, requests[0]!);
    expect(select(t.store.getState()).status).toBe('loading');
    await loadSeries(t.context, requests[1]!);
    expect(select(t.store.getState())).toEqual({ status: 'error', code: 'not_found', data: null, window: null });
    t.client.on('GET /v1/monitoring/series', () => ({ points: [[iso(T0), 8]], ...WINDOW }));
    await loadSeries(t.context, requests[1]!);
    const ready = select(t.store.getState());
    expect(ready.status).toBe('ready');
    expect(ready.window).toEqual(HUB_WINDOW);
    expect(ready.data!.series.map((item) => item.values)).toEqual([[5], [8]]);
    t.store.update('monitoring', (state) => ({ ...state, orgs: { ...state.orgs } }));
    expect(select(t.store.getState())).toBe(ready);
  });

  it('reads the further metric of a chart with the window the hub answered for the first (same buckets)', async () => {
    const t = setup();
    const network = CHARTS.find((chart) => chart.id === 'network')!;
    const requests = network.metrics.map((metric) => ({ kind: 'device' as const, id: DEV, metric, range: '15m' }));
    // the first read lands in one window; a later read by range would already answer the next one
    let next = { ...WINDOW };
    t.client.on('GET /v1/monitoring/series', (_body, target) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      const window = query.has('range')
        ? next
        : { from: query.get('from')!, to: query.get('to')!, step: Number(query.get('step')), rollup: false };
      next = { ...WINDOW, from: iso(T0), to: iso(T0 + 900_000) };
      const at = Date.parse(window.from);
      return { points: [[iso(at), query.get('metric') === 'net_rx_rate' ? 1000 : 2000]], ...window };
    });
    await loadChart(t.context, requests);
    const targets = t.client.of('GET /v1/monitoring/series').map((call) => call.target);
    expect(targets).toHaveLength(2);
    expect(targets[0]).toContain('metric=net_rx_rate&range=15m');
    expect(Object.fromEntries(new URL(targets[1]!, 'https://hub.example').searchParams)).toEqual({
      entity_kind: 'device',
      entity_id: DEV,
      metric: 'net_tx_rate',
      from: WINDOW.from,
      to: WINDOW.to,
      step: '15',
    });
    const chart = selectChart(network, requests)(t.store.getState());
    expect(chart.window).toEqual(HUB_WINDOW);
    expect(chart.data).toEqual({
      x: [(T0 - 900_000) / 1000],
      series: [
        { metric: 'net_rx_rate', values: [1000] },
        { metric: 'net_tx_rate', values: [2000] },
      ],
    });
    // loaded already: no read again; no requests: nothing
    await loadChart(t.context, requests);
    await loadChart(t.context, []);
    expect(t.client.of('GET /v1/monitoring/series')).toHaveLength(2);
  });

  it('reads the open charts again on their interval while the page is visible, until stopped', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const t = setup();
      const request = { kind: 'device' as const, id: DEV, metric: 'cpu_ratio' as const, range: '1h' };
      t.client.on('GET /v1/monitoring/series', () => ({ points: [[iso(T0), 0.5]], ...WINDOW }));
      await loadChart(t.context, [request]);
      const every = 60_000;
      let visible = true;
      const stop = pollCharts(t.context, [[request]], every, () => visible);
      const reads = () => t.client.of('GET /v1/monitoring/series').length;
      vi.advanceTimersByTime(every);
      await vi.waitFor(() => expect(reads()).toBe(2));
      // the re-read ends (its answer applied) before the next tick
      await vi.waitFor(() =>
        expect(t.store.getState().monitoring.series[seriesKey(request)]?.points).toEqual([[T0, 0.5]]),
      );
      for (let turn = 0; turn < 10; turn += 1) await Promise.resolve();
      // a hidden page reads nothing; a stopped poll neither
      visible = false;
      vi.advanceTimersByTime(every);
      visible = true;
      stop();
      vi.advanceTimersByTime(every);
      expect(reads()).toBe(2);
      // without a page (no document) the poll reads as on a visible one
      const plain = pollCharts(t.context, [[request]], every);
      vi.advanceTimersByTime(every);
      await vi.waitFor(() => expect(reads()).toBe(3));
      plain();
      for (let turn = 0; turn < 10; turn += 1) await Promise.resolve();
      // in a page its visibility decides: a hidden one reads nothing, a visible one reads again
      vi.stubGlobal('document', { visibilityState: 'hidden' });
      const paged = pollCharts(t.context, [[request]], every);
      vi.advanceTimersByTime(every);
      expect(reads()).toBe(3);
      vi.stubGlobal('document', { visibilityState: 'visible' });
      vi.advanceTimersByTime(every);
      await vi.waitFor(() => expect(reads()).toBe(4));
      paged();
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });

  it('reads no further metric of a chart whose first series failed or was dropped', async () => {
    const t = setup();
    const memory = CHARTS.find((chart) => chart.id === 'memory')!;
    const requests = memory.metrics.map((metric) => ({ kind: 'vm' as const, id: 'vm-1', metric, range: '24h' }));
    t.client.on('GET /v1/monitoring/series', () => {
      throw new HubError('not_found', 404);
    });
    await loadChart(t.context, requests);
    expect(t.client.calls).toHaveLength(1);
    expect(selectChart(memory, requests)(t.store.getState())).toMatchObject({ status: 'error', code: 'not_found' });
    // dropped while the first loaded, and opened again: only the new read goes on to the second metric
    dropSeries(t.store, requests.map(seriesKey));
    const gates = [deferred<unknown>(), deferred<unknown>()];
    const answers = [...gates.map((gate) => () => gate.promise), () => ({ points: [], ...WINDOW })];
    t.client.on('GET /v1/monitoring/series', () => answers.shift()!());
    const closed = loadChart(t.context, requests);
    dropSeries(t.store, requests.map(seriesKey));
    const opened = loadChart(t.context, requests);
    gates[0]!.resolve({ points: [], ...WINDOW });
    await closed;
    gates[1]!.resolve({ points: [], ...WINDOW });
    await opened;
    expect(t.client.calls.map((call) => call.target.includes('range=24h'))).toEqual([true, true, true, false]);
    expect(selectChart(memory, requests)(t.store.getState()).status).toBe('ready');
  });

  it('follows the VM of a listed session from session frames', async () => {
    const t = setup();
    t.client.on('GET /v1/monitoring/overview', () => overviewBody());
    // no active org, or a malformed frame: nothing changes
    const empty = t.store.getState().monitoring;
    frames.session(t.store, { session: { session_id: S1, vm_id: 'vm-1' } });
    setActiveOrg(t.store, ORG);
    frames.session(t.store, { session: { session_id: S1, vm_id: 'vm-1' } }); // the overview is not loaded yet
    expect(t.store.getState().monitoring).toBe(empty);
    await loadOverview(t.context, ORG);
    const before = t.store.getState().monitoring;
    frames.session(t.store, null);
    frames.session(t.store, { session: 'x' });
    frames.session(t.store, { session: { vm_id: 'vm-1' } });
    frames.session(t.store, { session: { session_id: S1, vm_id: 'vm-00000001' } }); // unchanged
    frames.session(t.store, { session: { session_id: 'unlisted', vm_id: 'vm-1' } });
    expect(t.store.getState().monitoring).toBe(before);
    const sessions = () => orgMonitoring(t.store.getState().monitoring, ORG).overview!.sessions;
    frames.session(t.store, { session: { session_id: S1, vm_id: 'vm-00000002' } });
    expect(sessions().map((item) => item.vm_id)).toEqual(['vm-00000002', 'vm-00000002']);
    frames.session(t.store, { session: { session_id: S2, vm_id: null } }); // the hub never takes a VM away
    expect(sessions()[1]!.vm_id).toBe('vm-00000002');
    frames.session(t.store, { session: { session_id: S2 } });
    expect(sessions()[1]!.vm_id).toBeNull();
  });

  it('keeps the VM a later frame named when the frame of the step itself arrives after it (#5765)', async () => {
    const t = setup();
    t.client.on('GET /v1/monitoring/overview', () => overviewBody());
    setActiveOrg(t.store, ORG);
    await loadOverview(t.context, ORG);
    const transition = { seq: 6, state: 'prompt_delivering', reason: null, at: 'a', received_at: 'b' };
    const frame = (vm: string | null) => ({
      session: sessionRow({ org: ORG, wg: WG, me: { id: 'u' } } as never, {
        session_id: S1,
        state: 'prompt_delivering',
        vm_id: vm,
      }),
      transition,
    });
    const tell = (data: unknown) => applyFrame(t.store, 'session', data, 0);
    const shown = () => orgMonitoring(t.store.getState().monitoring, ORG).overview!.sessions[0]!.vm_id;
    tell({ ...frame('vm-00000009'), vm_corrected: true, vm_correction: 2 });
    expect(shown()).toBe('vm-00000009');
    tell({ ...frame('vm-00000007'), vm_corrected: true, vm_correction: 1 }); // an earlier correction
    tell(frame(null));
    tell(frame('vm-00000008'));
    expect(shown()).toBe('vm-00000009');
    // after a reconnect a correction may have been missed: the next frame names the VM again
    applyFrame(t.store, 'hello', {}, 0);
    tell(frame('vm-00000008'));
    expect(shown()).toBe('vm-00000008');
  });

  it.each(['first', 'next'])('keeps the VM a frame named while the %s read was under way (#5875)', async (which) => {
    const t = setup();
    t.client.on('GET /v1/monitoring/overview', () => overviewBody());
    setActiveOrg(t.store, ORG);
    if (which === 'next') await loadOverview(t.context, ORG);
    const vms = () => orgMonitoring(t.store.getState().monitoring, ORG).overview!.sessions.map((each) => each.vm_id);
    const tell = (vm: string) => frames.session(t.store, { session: { session_id: S1, vm_id: vm } });
    const reading = (answer: unknown = overviewBody()) => {
      const gate = deferred<unknown>();
      t.client.on('GET /v1/monitoring/overview', () => gate.promise);
      const read = loadOverview(t.context, ORG);
      return () => {
        gate.resolve(answer);
        return read;
      };
    };
    const first = reading();
    tell('vm-00000008');
    tell('vm-00000009');
    frames.session(t.store, { session: { session_id: 'unlisted', vm_id: 'vm-1' } });
    await first();
    expect(vms()[0]).toBe('vm-00000009');
    // the next read was asked after them, so its answer knows better
    await reading()();
    expect(vms()[0]).toBe('vm-00000001');
    // after a reconnect a later change may have been missed, which only the answer knows
    for (const type of ['hello', 'resync']) {
      const read = reading();
      tell('vm-00000009');
      applyFrame(t.store, type, {}, 0);
      await read();
      expect(vms()[0]).toBe('vm-00000001');
    }
  });
});

describe('audit slice', () => {
  const page = (rows: unknown[], next: string | null) => ({ rows, next_before: next });
  const AGENT_1 = {
    task_id: TASK,
    number: 4,
    agent_path: null,
    parent_session_id: null,
    handle: '#4',
    main_handle: '#4',
  };
  const AGENT_2 = {
    task_id: TASK,
    number: 4,
    agent_path: '1',
    parent_session_id: S1,
    handle: '#4.1',
    main_handle: '#4',
  };

  it('loads the first page and the next one, newest first', async () => {
    const t = setup();
    const key = viewKey(ORG, NO_FILTERS);
    expect(auditView(t.store.getState().audit, key)).toMatchObject({ status: 'loading', rows: [] });
    t.client.on(`GET /v1/orgs/${ORG}/audit`, (_body, target) =>
      target.includes('before=')
        ? { ...page([auditRow(1, T0)], null), actors: { [S2]: AGENT_2 } }
        : { ...page([auditRow(3, T0 + 2), auditRow(2, T0 + 1)], 'c2'), actors: { [S1]: AGENT_1 } },
    );
    await loadAudit(t.context, ORG, NO_FILTERS);
    let view = auditView(t.store.getState().audit, key);
    expect(view).toMatchObject({ status: 'ready', next: 'c2' });
    expect(view.rows.map((row) => row.seq)).toEqual([3, 2]);
    await loadAudit(t.context, ORG, NO_FILTERS, true);
    view = auditView(t.store.getState().audit, key);
    expect(view.rows.map((row) => row.seq)).toEqual([3, 2, 1]);
    expect(view.next).toBeNull();
    // the agent actors of every page stay with the view
    expect(view.actors).toEqual({ [S1]: AGENT_1, [S2]: AGENT_2 });
    await loadAudit(t.context, ORG, NO_FILTERS, true);
    expect(t.client.calls).toHaveLength(2);
  });

  it('sends the time window to the hub and shows the rows it answers, one page per load (rule E-58)', async () => {
    const t = setup();
    const filters = { ...NO_FILTERS, from: T0, to: T0 + 999 };
    t.client.on(`GET /v1/orgs/${ORG}/audit`, (_body, target) =>
      target.includes('before=') ? page([auditRow(1, T0)], null) : page([auditRow(2, T0 + 500)], 'c1'),
    );
    await loadAudit(t.context, ORG, filters);
    const query = new URL(t.client.calls[0]!.target, 'http://x').searchParams;
    expect([query.get('from'), query.get('to')]).toEqual([iso(T0), iso(T0 + 999)]);
    // one view per filter set, the time window too
    expect(viewKey(ORG, filters)).not.toBe(viewKey(ORG, NO_FILTERS));
    expect(auditView(t.store.getState().audit, viewKey(ORG, filters)).rows.map((row) => row.seq)).toEqual([2]);
    await loadAudit(t.context, ORG, filters, true);
    expect(t.client.calls).toHaveLength(2);
    expect(new URL(t.client.calls[1]!.target, 'http://x').searchParams.get('before')).toBe('c1');
    const view = auditView(t.store.getState().audit, viewKey(ORG, filters));
    expect(view.rows.map((row) => row.seq)).toEqual([2, 1]);
    expect(view.next).toBeNull();
  });

  it('keeps each order as a view of its own and says whether the hub took it', async () => {
    const t = setup();
    const order = { sort: 'oldest', text: '', filters: {} } as const;
    const key = viewKey(ORG, NO_FILTERS, undefined, 'oldest');
    expect(key).not.toBe(viewKey(ORG, NO_FILTERS));
    const seqs = () => auditView(t.store.getState().audit, key).rows.map((row) => row.seq);
    t.client.on(`GET /v1/orgs/${ORG}/audit`, (_body, target) =>
      target.includes('before=')
        ? page([auditRow(3, T0 + 2)], null)
        : page([auditRow(1, T0), auditRow(2, T0 + 1)], 'c'),
    );
    await loadAudit(t.context, ORG, NO_FILTERS, false, undefined, order);
    await loadAudit(t.context, ORG, NO_FILTERS, true, undefined, order);
    expect(seqs()).toEqual([1, 2, 3]);
    expect(t.client.calls.every((call) => call.target.includes('sort=oldest'))).toBe(true);
    expect(t.store.getState().audit.ordered).toEqual({ [ORG]: true });
    // a hub of before (another client, so nothing of the refusal is known): its own list, and no order is offered
    const old = setup();
    old.client.on(`GET /v1/orgs/${ORG}/audit`, (_body, target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return page([auditRow(2, T0 + 1), auditRow(1, T0)], null);
    });
    await loadAudit(old.context, ORG, NO_FILTERS, false, undefined, order);
    expect(auditView(old.store.getState().audit, key)).toMatchObject({ status: 'ready', next: null });
    expect(old.store.getState().audit.ordered).toEqual({ [ORG]: false });
    // a page without an order says nothing of it
    await loadAudit(old.context, ORG, NO_FILTERS, false, 10);
    expect(old.store.getState().audit.ordered).toEqual({ [ORG]: false });
    expect(old.client.calls.at(-1)!.target).not.toContain('sort=');
  });

  it('keeps loaded rows on a failure and drops late answers', async () => {
    const t = setup();
    t.client.on(`GET /v1/orgs/${ORG}/audit`, () => page([auditRow(2, T0)], 'c'));
    await loadAudit(t.context, ORG, NO_FILTERS);
    t.client.on(`GET /v1/orgs/${ORG}/audit`, () => {
      throw new HubError('rate_limited', 429);
    });
    await loadAudit(t.context, ORG, NO_FILTERS, true);
    const key = viewKey(ORG, NO_FILTERS);
    expect(auditView(t.store.getState().audit, key)).toMatchObject({
      status: 'error',
      code: 'rate_limited',
      next: 'c',
    });
    expect(auditView(t.store.getState().audit, key).rows).toHaveLength(1);
    const ok = deferred<unknown>();
    t.client.on(`GET /v1/orgs/${ORG}/audit`, () => ok.promise);
    const late = loadAudit(t.context, ORG, NO_FILTERS);
    t.store.reset();
    ok.resolve(page([], null));
    await late;
    expect(t.store.getState().audit.views).toEqual({});
    const failing = deferred<unknown>();
    t.client.on(`GET /v1/orgs/${ORG}/audit`, () => failing.promise);
    const lateError = loadAudit(t.context, ORG, NO_FILTERS);
    t.store.reset();
    failing.resolve(Promise.reject(new HubError('not_found', 404)));
    await lateError;
    expect(t.store.getState().audit.views).toEqual({});
  });

  it('verifies the chain', async () => {
    const t = setup();
    expect(verifyState(t.store.getState().audit, ORG)).toEqual({ status: 'ready', code: null, result: null, at: null });
    const head = { seq: 4, hash: 'a'.repeat(64) };
    t.client.on(`GET /v1/orgs/${ORG}/audit/verify`, () => ({ ok: true, head, checkpoint: null }));
    await verifyAudit(t.context, ORG);
    expect(verifyState(t.store.getState().audit, ORG)).toEqual({
      status: 'ready',
      code: null,
      result: { ok: true, state: null, head, checkpoint: null, stored: null, proof: null, anchor: null },
      at: T0,
    });
    // the stored verification of the hub's job (ADR-1191), as the hub sent it
    const stored = {
      verified: { seq: 3, hash: 'b'.repeat(64), at: '2026-11-21T12:00:00.000Z' },
      unverified: 1,
      broken_seq: null,
      swept: { started_at: '2026-11-21T11:00:00.000Z', seq: 2 },
    };
    t.client.on(`GET /v1/orgs/${ORG}/audit/verify`, () => ({
      ok: true,
      state: 'pending',
      head,
      checkpoint: null,
      ...stored,
    }));
    await verifyAudit(t.context, ORG);
    expect(verifyState(t.store.getState().audit, ORG).result?.state).toBe('pending');
    expect(verifyState(t.store.getState().audit, ORG).result?.stored).toEqual({
      verified: stored.verified,
      unverified: 1,
      brokenSeq: null,
      swept: { startedAt: '2026-11-21T11:00:00.000Z', seq: 2 },
    });
    t.client.on(`GET /v1/orgs/${ORG}/audit/verify`, () => {
      throw new HubError('forbidden', 403);
    });
    await verifyAudit(t.context, ORG);
    expect(verifyState(t.store.getState().audit, ORG)).toMatchObject({ status: 'error', code: 'forbidden' });
    for (const answer of [Promise.resolve({ ok: true, head, checkpoint: null }), Promise.reject(new Error('x'))]) {
      const gate = deferred<unknown>();
      t.client.on(`GET /v1/orgs/${ORG}/audit/verify`, () => gate.promise);
      const late = verifyAudit(t.context, ORG);
      t.store.reset();
      gate.resolve(answer);
      await late;
      expect(t.store.getState().audit.verify).toEqual({});
    }
  });
});
