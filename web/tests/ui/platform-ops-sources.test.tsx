// U-WEB-ui-platform-ops-sources (06-web.md section 7.7, ADR-4755): the page and its menu entry only for platform
// admins, with no read for anyone else; every result with its words and values; the empty list; a failed read; a result
// that turns grey when it ends, also while no read succeeds; and the reads - on a frame, after a reconnect, when the
// page is shown again, shortly before and at the end of a result, and never on a period.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { LEAD_MS } from '../../src/core/platform/ops-sources';
import { frames } from '../../src/core/store/slices/opsSources';
import { setPlatform } from '../../src/core/store/slices/orgs';
import { PlatformOpsSourcesScreen } from '../../src/ui/screens/platform-ops-sources/PlatformOpsSourcesScreen';
import { nav } from '../../src/ui/screens/platform-ops-sources/nav';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { mount } from './org-world';

const PATH = '/platform/operations/sources';
const READ = 'GET /v1/platform/ops-sources';
const at = [{ path: PATH, element: <PlatformOpsSourcesScreen /> }];
const NOW = Date.parse('2026-12-31T10:00:00.000Z');
const MINUTE = 60_000;

/** Grants (or not) the role `operator` to the world's user in the browser's verified platform log. */
function operator(w: OrgWorld, granted: boolean) {
  const current = w.store.getState().orgs.platform!;
  const roles = granted ? new Map([[pairKey(w.me.id, 'operator'), 1]]) : new Map<string, number>();
  setPlatform(w.store, new VerifiedPlatformLog(current.entries, [...current.states, current.state.with({ roles })]));
}

const item = (kind: string, state: string, colour: string, value: object = {}, ends: number | null = 3 * MINUTE) => ({
  kind,
  state,
  colour,
  value,
  measured_at: ends === null ? null : formatTime(Date.now()),
  stale_at: ends === null ? null : formatTime(Date.now() + ends),
  changed_at: formatTime(Date.now()),
});
const source = (name: string, items: readonly object[], retired = false) => ({
  id: name,
  kind: 'hub_env',
  name,
  origin: 'https://hub-a.example',
  created_at: formatTime(NOW),
  retired_at: retired ? formatTime(NOW) : null,
  items,
});
const answer = (...sources: readonly object[]) => ({ sources, truncated: false });

async function world(): Promise<OrgWorld> {
  const w = await orgWorld();
  operator(w, true);
  return w;
}

const settle = () => act(async () => void (await vi.advanceTimersByTimeAsync(0)));
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const rows = () => screen.queryAllByTestId('platform-ops-sources.item');

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'], now: NOW });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('the operations sources', () => {
  it('waits for the platform log and shows and reads nothing without the right', async () => {
    const none = await orgWorld({ noPlatform: true });
    mount(none, at, PATH);
    expect(screen.getByTestId('platform-ops-sources.waiting')).toBeVisible();
    const w = await orgWorld();
    operator(w, false);
    mount(w, at, PATH);
    await settle();
    expect(screen.getByTestId('platform-ops-sources.forbidden')).toBeVisible();
    expect(screen.queryByTestId('platform-ops-sources.list')).toBeNull();
    expect([...none.client.of(READ), ...w.client.of(READ)]).toEqual([]);
    const [entry] = nav;
    expect(entry!.hidden!(none.store.getState())).toBe(true);
    expect(entry!.hidden!(w.store.getState())).toBe(true);
    operator(w, true);
    expect(entry!.hidden!(w.store.getState())).toBe(false);
  });

  it('shows every result with its state in words, its values and its ring', async () => {
    const w = await world();
    w.client.on(READ, () =>
      answer(
        source('hub-env-a', [
          item('hub', 'unreachable', 'red'),
          item('backup', 'ok', 'green', { last_success_at: formatTime(NOW - MINUTE) }),
          item('host', 'high', 'yellow', { cpu_percent: 12, mem_percent: 81, disk_percent: 40 }),
          item('log_access', 'not_reported', 'grey', {}, null),
        ]),
        source('live-a', [item('live_tests', 'passed', 'green', { passed: 5, failed: 0 })]),
        source('hub-env-old', [item('hub', 'ok', 'green')], true),
      ),
    );
    mount(w, at, PATH);
    expect(screen.getByTestId('platform-ops-sources.loading')).toBeVisible();
    await settle();
    const [hub, backup, host, log, tests, ...more] = rows();
    expect(more).toEqual([]); // the retired source is not on the page
    expect(hub).toHaveTextContent('hub-env-a · Hub');
    expect(hub).toHaveTextContent('Not reachable through its public address');
    expect(backup).toHaveTextContent('last good one');
    expect(host).toHaveTextContent('CPU 12 %, memory 81 %, disk 40 %');
    expect(log).toHaveTextContent('Nothing reported yet');
    expect(within(log!).queryByTestId('platform-ops-sources.item.measured')).toBeNull();
    expect(tests).toHaveTextContent('live-a · Live tests');
    expect(tests).toHaveTextContent('5 passed, 0 failed');
    const tones = rows().map((row) => within(row).getByTestId('platform-ops-sources.item.state').dataset.tone);
    expect(tones).toEqual(['bad', 'good', 'warn', 'neutral', 'good']);
    expect(document.body.textContent).not.toContain('hub-a.example');
  });

  it('leaves a value out that was not measured', async () => {
    const w = await world();
    w.client.on(READ, () =>
      answer(
        source('hub-env-a', [
          item('backup', 'unknown', 'grey'),
          item('host', 'ok', 'green', { cpu_percent: 1 }),
          item('live_tests', 'not_checked', 'grey', { last_success_at: 'x' }),
        ]),
        source('hub-env-b', [item('backup', 'ok', 'green', { last_success_at: 'x' })]),
      ),
    );
    mount(w, at, PATH);
    await settle();
    expect(rows()).toHaveLength(4);
    for (const row of rows()) expect(row).not.toHaveTextContent('Value');
  });

  it('says that no source is registered', async () => {
    const w = await world();
    w.client.on(READ, () => answer());
    mount(w, at, PATH);
    await settle();
    expect(screen.getByTestId('platform-ops-sources.empty')).toHaveTextContent('No source is registered yet.');
    await pass(60 * MINUTE);
    expect(w.client.of(READ)).toHaveLength(1);
  });

  it('turns a result grey when it ends, also while no read succeeds, and never reads on a period', async () => {
    const w = await world();
    let fail = false;
    w.client.on(READ, () => {
      if (fail) throw new HubError('unavailable', 503);
      return answer(source('hub-env-a', [item('hub', 'ok', 'green')]));
    });
    mount(w, at, PATH);
    await settle();
    fail = true;
    expect(rows()[0]).toHaveAttribute('data-colour', 'green');
    await pass(3 * MINUTE - LEAD_MS);
    expect(w.client.of(READ)).toHaveLength(2);
    expect(rows()[0]).toHaveAttribute('data-colour', 'green');
    // the rows stay below the failure, which reads again on demand
    expect(screen.getByTestId('platform-ops-sources.failed')).toHaveAttribute('data-code', 'unavailable');
    await pass(LEAD_MS);
    expect(rows()[0]).toHaveAttribute('data-colour', 'grey');
    expect(rows()[0]).toHaveTextContent('Out of date');
    expect(w.client.of(READ)).toHaveLength(3);
    await pass(60 * MINUTE);
    expect(w.client.of(READ)).toHaveLength(3);
    fail = false;
    fireEvent.click(screen.getByTestId('platform-ops-sources.reload'));
    await settle();
    expect(screen.queryByTestId('platform-ops-sources.failed')).toBeNull();
    expect(rows()[0]).toHaveAttribute('data-colour', 'green');
  });

  it('stays green while the hub renews a result without a frame', async () => {
    const w = await world();
    w.client.on(READ, () => answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    mount(w, at, PATH);
    await settle();
    for (let step = 0; step < 20; step += 1) {
      await pass(MINUTE / 2);
      expect(rows()[0]).toHaveAttribute('data-colour', 'green');
    }
  });

  it('shows a failed first read with its reason', async () => {
    const w = await world();
    w.client.on(READ, () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, at, PATH);
    await settle();
    expect(screen.getByTestId('platform-ops-sources.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('platform-ops-sources.empty')).toBeNull();
  });

  it('reads on a frame and when shown again, not while hidden, and takes the newest answer only', async () => {
    const w = await world();
    const waiting: ((value: unknown) => void)[] = [];
    let failOld: (reason: unknown) => void = () => undefined;
    w.client.on(READ, () => new Promise((resolve) => waiting.push(resolve)));
    mount(w, at, PATH);
    act(() => frames.platform_ops_sources(w.store));
    expect(waiting).toHaveLength(2);
    waiting[1]!(answer(source('hub-env-b', [item('hub', 'ok', 'green')])));
    await settle();
    waiting[0]!(answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    await settle();
    expect(rows()).toHaveLength(1);
    expect(rows()[0]).toHaveTextContent('hub-env-b');
    // a failure of a read a newer one replaced changes nothing either
    w.client.on(READ, () => new Promise((_, reject) => (failOld = reject)));
    act(() => frames.platform_ops_sources(w.store));
    const fail = failOld;
    w.client.on(READ, () => answer(source('hub-env-c', [])));
    act(() => frames.platform_ops_sources(w.store));
    fail(new HubError('unavailable', 503));
    await settle();
    expect(screen.queryByTestId('platform-ops-sources.failed')).toBeNull();
    expect(screen.getByTestId('platform-ops-sources.empty')).toBeVisible();

    const reads = w.client.of(READ).length;
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(w.client.of(READ)).toHaveLength(reads);
    visibility.mockReturnValue('visible');
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(w.client.of(READ)).toHaveLength(reads + 1);
    await settle();
  });
});
