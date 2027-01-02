// U-WEB-ui-platform-ops-sources (06-web.md section 7.7, ADR-4755): the page and its menu entry only for platform
// admins, with no read for anyone else; every result with its words and values, the age of the last good backup among
// them; how a source is registered; the empty list; a failed read, which keeps the rows unless the access is lost,
// whichever read learns of that; a result that turns grey when it ends, without a read, and ages, both whatever the
// browser's clock says and whenever it is set; and the reads - on a frame, after a reconnect and when the page is shown
// again, and never by a timer.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { exactTime } from '../../src/core/calm/time';
import { formatTime } from '../../src/core/encoding/time';
import { localTimeZone } from '../../src/core/i18n';
import { VerifiedPlatformLog } from '../../src/core/log/platform';
import { pairKey } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { frames } from '../../src/core/store/slices/opsSources';
import { setPlatform } from '../../src/core/store/slices/orgs';
import {
  PlatformOpsSourcesScreen,
  SOURCES_GUIDE,
} from '../../src/ui/screens/platform-ops-sources/PlatformOpsSourcesScreen';
import { nav } from '../../src/ui/screens/platform-ops-sources/nav';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { WEB_DIR } from '../helpers';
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
const answer = (...sources: readonly object[]) => ({ as_of: formatTime(Date.now()), sources, truncated: false });

async function world(): Promise<OrgWorld> {
  const w = await orgWorld();
  operator(w, true);
  return w;
}

const settle = () => act(async () => void (await vi.advanceTimersByTimeAsync(0)));
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const rows = () => screen.queryAllByTestId('platform-ops-sources.item');

beforeEach(() => {
  const toFake = ['Date', 'performance', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] as const;
  vi.useFakeTimers({ toFake: [...toFake], now: NOW });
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
          item('backup', 'ok', 'green', { last_success_at: formatTime(NOW - 7 * 60 * MINUTE) }),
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
    expect(backup).toHaveTextContent('last good one 7 h ago');
    expect(host).toHaveTextContent('CPU 12 %, memory 81 %, disk 40 %');
    expect(log).toHaveTextContent('Nothing reported yet');
    expect(within(log!).queryByTestId('platform-ops-sources.item.measured')).toBeNull();
    expect(tests).toHaveTextContent('live-a · Live tests');
    expect(tests).toHaveTextContent('5 passed, 0 failed');
    const tones = rows().map((row) => within(row).getByTestId('platform-ops-sources.item.state').dataset.tone);
    expect(tones).toEqual(['bad', 'good', 'warn', 'neutral', 'good']);
    expect(document.body.textContent).not.toContain('hub-a.example');
    // the age counts on from the stored time, without a read
    await pass(60 * MINUTE);
    expect(rows()[1]).toHaveTextContent('last good one 8 h ago');
    expect(w.client.of(READ)).toHaveLength(1);
  });

  it('shows the failed tests below their result and the passed ones on demand, grey once out of date', async () => {
    const w = await world();
    const single = (name: string, duration_ms: number) => ({ name, group: 'pages', duration_ms });
    const live = (name: string, value: object) =>
      source(name, [item('live_tests', 'failed', 'red', { passed: 2, failed: 1, ...value })]);
    w.client.on(READ, () =>
      answer(
        live('live-a', {
          failed_tests: [single('opens the start page', 1234)],
          passed_tests: [single('same name', 40), single('same name', 5000)],
        }),
        live('live-b', {}),
      ),
    );
    mount(w, at, PATH);
    await settle();
    const tests = () => screen.queryAllByTestId('platform-ops-sources.test');
    const colours = () => tests().map((row) => row.dataset.colour);
    expect(rows()).toHaveLength(2);
    expect(tests()).toHaveLength(1);
    expect(tests()[0]).toHaveTextContent('live-a · pages · opens the start page');
    expect(tests()[0]).toHaveTextContent('Failed');
    expect(tests()[0]).toHaveTextContent('took 1.23 s');
    expect(within(tests()[0]!).queryByTestId('platform-ops-sources.item.measured')).toBeNull();
    // only the source whose report named passed tests offers them
    const button = () => screen.getByTestId('platform-ops-sources.item.tests');
    expect(button()).toHaveTextContent(/^Passed tests$/);
    expect(button()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(button());
    expect(button()).toHaveAttribute('aria-expanded', 'true');
    expect(colours()).toEqual(['red', 'green', 'green']);
    expect(tests()[1]).toHaveTextContent('took 0.04 s');
    expect(tests()[2]).toHaveTextContent('took 5 s');
    await pass(3 * MINUTE);
    expect(colours()).toEqual(['grey', 'grey', 'grey']);
    expect(tests()[0]).toHaveTextContent('Out of date');
    fireEvent.click(button());
    expect(tests()).toHaveLength(1);
    expect(w.client.of(READ)).toHaveLength(1);
  });

  it('says in a sentence that a command registers and retires a source, and links the guide', async () => {
    const w = await world();
    w.client.on(READ, () => answer());
    mount(w, at, PATH);
    await settle();
    expect(screen.getByTestId('platform-ops-sources.manage')).toHaveTextContent(
      'Sources are registered and retired with a command of the agent tool, not on this page.',
    );
    expect(screen.getByTestId('platform-ops-sources.guide')).toHaveAttribute('href', SOURCES_GUIDE);
    // the link names a section the guide has
    const [path, anchor] = SOURCES_GUIDE.split('/blob/develop/')[1]!.split('#');
    expect(path).toBe('docs/platform/runbooks/hub-operation.md');
    const guide = readFileSync(join(WEB_DIR, '..', 'docs/platform/runbooks/hub-operation.md'), 'utf8');
    const headings = guide.match(/^#+ .*$/gm)!;
    const anchors = headings.map((line) =>
      line
        .replace(/^#+ /, '')
        .toLowerCase()
        .replace(/[^a-z0-9 -]/g, '')
        .replaceAll(' ', '-'),
    );
    expect(anchors).toContain(anchor);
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

  it('turns a result grey when it ends, without a read, and never reads by a timer', async () => {
    const w = await world();
    w.client.on(READ, () =>
      answer(source('hub-env-a', [item('hub', 'ok', 'green'), item('host', 'ok', 'green', {}, 5 * MINUTE)])),
    );
    mount(w, at, PATH);
    await settle();
    const colours = () => rows().map((row) => row.dataset.colour);
    await pass(3 * MINUTE - 1);
    expect(colours()).toEqual(['green', 'green']);
    await pass(1);
    expect(colours()).toEqual(['grey', 'green']);
    expect(rows()[0]).toHaveTextContent('Out of date');
    await pass(2 * MINUTE);
    expect(colours()).toEqual(['grey', 'grey']);
    await pass(60 * MINUTE);
    expect(w.client.of(READ)).toHaveLength(1);
  });

  it('keeps the rows below a failed read, which end on time and are read again on demand', async () => {
    const w = await world();
    let fail = false;
    w.client.on(READ, () => {
      if (fail) throw new HubError('unavailable', 503);
      return answer(source('hub-env-a', [item('hub', 'ok', 'green')]));
    });
    mount(w, at, PATH);
    await settle();
    fail = true;
    act(() => frames.platform_ops_sources(w.store));
    await settle();
    expect(screen.getByTestId('platform-ops-sources.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(rows()[0]).toHaveAttribute('data-colour', 'green');
    await pass(3 * MINUTE);
    expect(rows()[0]).toHaveAttribute('data-colour', 'grey');
    fail = false;
    fireEvent.click(screen.getByTestId('platform-ops-sources.reload'));
    await settle();
    expect(screen.queryByTestId('platform-ops-sources.failed')).toBeNull();
    expect(rows()[0]).toHaveAttribute('data-colour', 'green');
  });

  it('turns a result grey on time while every further read fails, also with a clock behind the hub', async () => {
    const w = await world();
    const hub = (after: number) => formatTime(NOW + 120 * MINUTE + after); // two hours ahead of this browser
    let reads = 0;
    w.client.on(READ, () => {
      reads += 1;
      if (reads > 1) throw new HubError('unavailable', 503);
      const times = { measured_at: hub(0), stale_at: hub(3 * MINUTE), changed_at: hub(0) };
      return { ...answer(source('hub-env-a', [{ ...item('hub', 'ok', 'green'), ...times }])), as_of: hub(0) };
    });
    mount(w, at, PATH);
    await settle();
    await pass(3 * MINUTE - 1);
    act(() => frames.platform_ops_sources(w.store));
    await settle();
    expect(screen.getByTestId('platform-ops-sources.failed')).toBeVisible();
    expect(rows()[0]).toHaveAttribute('data-colour', 'green');
    await pass(1);
    expect(rows()[0]).toHaveAttribute('data-colour', 'grey');
  });

  it.each([
    ['back', -60 * MINUTE],
    ['back by a little', -MINUTE],
  ])('ends each of two results on time when the browser’s clock is set %s after the page loaded', async (_, step) => {
    const w = await world();
    w.client.on(READ, () =>
      answer(source('hub-env-a', [item('hub', 'ok', 'green'), item('host', 'ok', 'green', {}, 5 * MINUTE)])),
    );
    mount(w, at, PATH);
    await settle();
    const colours = () => rows().map((row) => row.dataset.colour);
    vi.setSystemTime(NOW + step);
    await pass(3 * MINUTE - 1);
    expect(colours()).toEqual(['green', 'green']);
    await pass(1);
    expect(colours()).toEqual(['grey', 'green']);
    await pass(2 * MINUTE - 1);
    expect(colours()).toEqual(['grey', 'green']);
    await pass(1);
    expect(colours()).toEqual(['grey', 'grey']);
    expect(w.client.of(READ)).toHaveLength(1);
  });

  it('ends a result that ended while the device slept, which only the browser’s clock knows of', async () => {
    const w = await world();
    w.client.on(READ, () =>
      answer(source('hub-env-a', [item('hub', 'ok', 'green', {}, 1000), item('host', 'ok', 'green')])),
    );
    mount(w, at, PATH);
    await settle();
    vi.setSystemTime(NOW + 60 * MINUTE);
    await pass(1000);
    expect(rows().map((row) => row.dataset.colour)).toEqual(['grey', 'grey']);
  });

  it.each([
    ['two hours behind', -120 * MINUTE, 0],
    ['two hours ahead', 120 * MINUTE, 0],
    ['set back by an hour after the page loaded', 0, -60 * MINUTE],
    ['set ahead by an hour after the page loaded', 0, 60 * MINUTE],
  ])('counts every age on the hub’s clock while the browser’s is %s', async (_, wrong, step) => {
    const w = await world();
    const hub = (after: number) => formatTime(NOW - wrong + after);
    const times = { measured_at: hub(-5 * MINUTE), stale_at: hub(180 * MINUTE), changed_at: hub(0) };
    const last = hub(-7 * 60 * MINUTE);
    const backup = { ...item('backup', 'ok', 'green', { last_success_at: last }), ...times };
    w.client.on(READ, () => ({ ...answer(source('hub-env-a', [backup])), as_of: hub(0) }));
    mount(w, at, PATH);
    await settle();
    const label = (part: string) => within(rows()[0]!).getByTestId(`platform-ops-sources.item.${part}`);
    const ages = () => ['measured', 'backup'].map((part) => label(part).querySelector('time')!.textContent);
    expect(ages()).toEqual(['5 min ago', '7 h ago']);
    vi.setSystemTime(NOW + step);
    await pass(60 * MINUTE);
    expect(ages()).toEqual(['1 h ago', '8 h ago']);
    // the exact time is the one the hub stored, not one moved by the difference of the clocks
    for (const [part, stored] of [
      ['measured', times.measured_at],
      ['backup', last],
    ] as const) {
      fireEvent.click(within(label(part)).getByTestId(`platform-ops-sources.item.${part}.toggle`));
      expect(label(part).querySelector('time')).toHaveAttribute('datetime', stored);
      const exact = exactTime(Date.parse(stored), { locale: 'en', timeZone: localTimeZone() });
      expect(within(label(part)).getByTestId(`platform-ops-sources.item.${part}.exact`)).toHaveTextContent(exact);
    }
  });

  it('names the exact time of what lies in the hub’s future, never a time to come', async () => {
    const w = await world();
    const ahead = formatTime(NOW + 30 * MINUTE);
    const backup = { ...item('backup', 'ok', 'green', { last_success_at: ahead }), measured_at: ahead };
    w.client.on(READ, () => answer(source('hub-env-a', [backup])));
    mount(w, at, PATH);
    await settle();
    const exact = exactTime(Date.parse(ahead), { locale: 'en', timeZone: localTimeZone() });
    for (const part of ['measured', 'backup'])
      expect(within(rows()[0]!).getByTestId(`platform-ops-sources.item.${part}`)).toHaveTextContent(exact);
    expect(rows()[0]).not.toHaveTextContent(/\bin \d/);
  });

  /** Every further read waits in the list until it is answered here. */
  const held = (w: OrgWorld) => {
    const reads: { resolve: (body: unknown) => void; reject: (reason: unknown) => void }[] = [];
    w.client.on(READ, () => new Promise((resolve, reject) => reads.push({ resolve, reject })));
    return reads;
  };
  const frame = (w: OrgWorld) => act(() => frames.platform_ops_sources(w.store));
  const show = (state: 'hidden' | 'visible') => {
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state);
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
  };
  const hide = () => {
    show('hidden');
    show('visible');
  };

  it.each([
    ['a frame', 401, 'session_expired', frame],
    ['a frame', 403, 'forbidden', frame],
    ['hiding the tab', 401, 'unauthorized', hide],
    ['hiding the tab', 403, 'forbidden', hide],
  ] as const)('takes the rows away when a read %s replaced is refused with %i', async (_, status, code, replace) => {
    const w = await world();
    w.client.on(READ, () => answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    mount(w, at, PATH);
    await settle();
    expect(rows()).toHaveLength(1);
    const reads = held(w);
    frame(w);
    replace(w);
    expect(reads).toHaveLength(2);
    reads[0]!.reject(new HubError(code, status));
    // an answer to what was asked for before the refusal brings nothing back, also right behind it
    reads[1]!.resolve(answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    await settle();
    expect(rows()).toEqual([]);
    expect(document.body.textContent).not.toContain('hub-env-a');
    expect(screen.getByTestId('platform-ops-sources.failed')).toHaveAttribute('data-code', code);
    // and neither does a failure after it
    expect(reads).toHaveLength(3);
    reads[2]!.reject(new HubError('unavailable', 503));
    await settle();
    expect(rows()).toEqual([]);
    expect(screen.getByTestId('platform-ops-sources.failed')).toHaveAttribute('data-code', 'unavailable');
    // a read that was asked for afterwards and succeeds shows them again
    frame(w);
    reads[3]!.resolve(answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    await settle();
    expect(rows()).toHaveLength(1);
    expect(reads).toHaveLength(4);
  });

  it('takes the rows away when the refusal of a replaced read follows a newer success, and reads once more', async () => {
    const w = await world();
    const reads = held(w);
    mount(w, at, PATH);
    frame(w);
    reads[1]!.resolve(answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    await settle();
    expect(rows()).toHaveLength(1);
    reads[0]!.reject(new HubError('forbidden', 403));
    await settle();
    expect(rows()).toEqual([]);
    expect(reads).toHaveLength(3);
    reads[2]!.reject(new HubError('forbidden', 403));
    await settle();
    expect(rows()).toEqual([]);
    expect(reads).toHaveLength(3); // a refused newest read asks for no other one
  });

  it('keeps the read asked for after a refusal when an older one is refused behind it', async () => {
    const w = await world();
    w.client.on(READ, () => answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    mount(w, at, PATH);
    await settle();
    const reads = held(w);
    for (let count = 0; count < 3; count += 1) frame(w);
    reads[0]!.reject(new HubError('forbidden', 403));
    await settle();
    expect(reads).toHaveLength(4);
    reads[1]!.reject(new HubError('forbidden', 403));
    await settle();
    expect(rows()).toEqual([]);
    expect(reads).toHaveLength(4);
    reads[3]!.resolve(answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    await settle();
    expect(rows()).toHaveLength(1);
  });

  it('asks once more however many of the waiting reads are refused, and not at all while hidden', async () => {
    const w = await world();
    w.client.on(READ, () => answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    mount(w, at, PATH);
    await settle();
    const reads = held(w);
    for (let count = 0; count < 3; count += 1) frame(w);
    show('hidden');
    for (const read of reads) read.reject(new HubError('forbidden', 403));
    await settle();
    expect(rows()).toEqual([]);
    expect(reads).toHaveLength(3);
    show('visible');
    frame(w);
    expect(reads).toHaveLength(5);
    for (const read of reads.slice(3)) read.reject(new HubError('forbidden', 403));
    await settle();
    expect(reads).toHaveLength(6);
    reads[5]!.reject(new HubError('forbidden', 403));
    await settle();
    expect(reads).toHaveLength(6);
    expect(rows()).toEqual([]);
  });

  it.each([
    ['unauthorized', 401],
    ['session_expired', 401],
    ['forbidden', 403],
  ])('takes the rows away when a read is refused as %s', async (code, status) => {
    const w = await world();
    let refused = false;
    w.client.on(READ, () => {
      if (refused) throw new HubError(code, status);
      return answer(source('hub-env-a', [item('hub', 'ok', 'green')]));
    });
    mount(w, at, PATH);
    await settle();
    expect(rows()).toHaveLength(1);
    refused = true;
    act(() => frames.platform_ops_sources(w.store));
    await settle();
    expect(rows()).toEqual([]);
    expect(document.body.textContent).not.toContain('hub-env-a');
    expect(screen.getByTestId('platform-ops-sources.failed')).toHaveAttribute('data-code', code);
    // a later failure brings nothing back
    w.client.on(READ, () => {
      throw new HubError('unavailable', 503);
    });
    act(() => frames.platform_ops_sources(w.store));
    await settle();
    expect(rows()).toEqual([]);
  });

  it('stays green while the frame of each renewed result brings its new times', async () => {
    const w = await world();
    w.client.on(READ, () => answer(source('hub-env-a', [item('hub', 'ok', 'green')])));
    mount(w, at, PATH);
    await settle();
    for (let step = 1; step <= 10; step += 1) {
      await pass(MINUTE);
      act(() => frames.platform_ops_sources(w.store));
      await settle();
      expect(rows()[0]).toHaveAttribute('data-colour', 'green');
      expect(w.client.of(READ)).toHaveLength(1 + step);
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
    act(() => frames.platform_ops_sources(w.store));
    expect(w.client.of(READ)).toHaveLength(reads);
    visibility.mockReturnValue('visible');
    act(() => void document.dispatchEvent(new Event('visibilitychange')));
    expect(w.client.of(READ)).toHaveLength(reads + 1);
    await settle();
  });
});
