// The rollout records in the device's signed status (ADR-1821 section 11, `core/release/rollout.ts`): the exact form of
// a record, what replaces and what is ignored, what is shown as not readable, that the gate's own reader ignores the
// records, what the records together say, every case shared with the agent tool
// (`contracts/release/rollout-status.json`), and the read of the bound target only through the simulated hub with the
// device's real signature.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { sealEntry } from '../../../src/core/deploy/mailbox';
import { parseStatus } from '../../../src/core/deploy/request';
import { NS_STATUS } from '../../../src/core/deploy/sshsig';
import { prepareTarget, sealTarget, storeTarget } from '../../../src/core/deploy/targets';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import {
  flowOf,
  isOver,
  MAX_N,
  parseRollout,
  readRollout,
  type Records,
  reportOf,
  STALE_MS,
} from '../../../src/core/release/rollout';
import { WEB_DIR } from '../../helpers';
import { type Device, device, header, NOW } from '../deploy/world';
import { TargetsHub } from '../deploy/targets-hub';
import { T0 } from '../log/world';
import { taskWorld } from '../tasks/world';

const ID = 'a'.repeat(64);
const OTHER = 'b'.repeat(64);
const HEAD = [
  'dfx-deploy-status-v1',
  'target agent-core/agent-hub',
  'time 2026-12-19T09:30:00Z',
  'deployed none',
  'request none',
];
const record = (change: Record<string, unknown> = {}) => ({
  v: 1,
  request: ID,
  n: 1,
  step: 'pause',
  device: null,
  state: 'done',
  started: '2026-12-19T09:10:00.000Z',
  ended: '2026-12-19T09:10:05.250Z',
  cause: null,
  ...change,
});
const statusText = (...lines: (string | object)[]) =>
  [...HEAD, ...lines.map((line) => (typeof line === 'string' ? line : JSON.stringify(line)))].join('\n').concat('\n');
const parse = (...lines: (string | object)[]) => parseRollout(statusText(...lines), ID);
const running = { state: 'running', ended: null };

describe('the records of a status text', () => {
  it('reads every step and state in the order of their numbers', () => {
    const found = parse(
      record({ n: 3, step: 'hub', ...running }),
      `approved ${ID} x ops=SHA256:x`,
      record(),
      record({ n: 2, step: 'pause', state: 'skipped', device: 'runner-1', cause: 'kept "as is"' }),
    );
    expect(found.lost).toBe(0);
    expect(found.rows.map((row) => row.n)).toEqual([1, 2, 3]);
    expect(found.rows[0]!.record).toEqual({
      n: 1,
      step: 'pause',
      device: null,
      state: 'done',
      started: Date.UTC(2026, 11, 19, 9, 10, 0),
      ended: Date.UTC(2026, 11, 19, 9, 10, 5, 250),
      cause: null,
    });
    expect(found.rows[1]!.record).toMatchObject({ state: 'skipped', device: 'runner-1', cause: 'kept "as is"' });
    for (const step of ['pause', 'backup', 'hub', 'canary', 'device', 'executor', 'reopen', 'done'])
      expect(parse(record({ step, device: step === 'reopen' ? 'runner-1' : null })).rows[0]!.record?.step).toBe(step);
  });

  it('leaves a status readable to the reader of the gate, which ignores the records', () => {
    const line = `rejected ${ID} 1 of 2 keys`;
    expect(parseStatus(statusText(line, record(), record({ n: 2 })))).toEqual(parseStatus(statusText(line)));
  });

  it('lets a later line of the same number replace the earlier one, also one that is not readable', () => {
    expect(parse(record(running), record()).rows).toHaveLength(1);
    expect(parse(record(running), record()).rows[0]!.record?.state).toBe('done');
    expect(parse(record(), record({ state: 'paused' })).rows).toEqual([{ n: 1, record: null }]);
  });

  it('ignores a record of another request, whatever else it holds, and a head line', () => {
    expect(parse(record({ request: OTHER }), record({ request: OTHER, v: 2 }))).toEqual({ rows: [], lost: 0 });
    expect(parseRollout(`${JSON.stringify(record())}\n`, ID)).toEqual({ rows: [], lost: 0 });
  });

  it.each([
    ['another version', { v: 2 }],
    ['an unknown step', { step: 'drain' }],
    ['an unknown state', { state: 'paused' }],
    ['a further key', { extra: 1 }],
    ['a missing key', { cause: undefined }],
    ['a time without milliseconds', { started: '2026-12-19T09:10:00Z' }],
    ['a time that does not exist', { started: '2026-02-30T09:10:00.000Z' }],
    ['a start that is no text', { started: 1 }],
    ['an end that is no time', { ended: 'later' }],
    ['an end before the start', { ended: '2026-12-19T09:09:59.999Z' }],
    ['a running step with an end', { state: 'running' }],
    ['a step that is done without an end', { ended: null }],
    ['a failed step without an end', { state: 'failed', ended: null }],
    ['a cause over 200 characters', { state: 'failed', cause: 'x'.repeat(201) }],
    ['an empty cause', { state: 'failed', cause: '' }],
    ['a cause with a control character', { state: 'failed', cause: 'a\u0007b' }],
    ['a failed step without a cause', { state: 'failed' }],
    ['a step that was not permitted without a cause', { state: 'not_permitted' }],
    ['a skipped step without a cause', { state: 'skipped' }],
    ['a step that is done with a cause', { cause: 'x' }],
    ['a running step with a cause', { ...running, cause: 'x' }],
    ['an unknown result that did not fail', { state: 'not_permitted', cause: 'State unknown: x' }],
    ['a missing thing that failed', { state: 'failed', cause: 'Not available: x' }],
    ['an end that runs', { step: 'done', ...running }],
    ['an end that was skipped', { step: 'done', state: 'skipped', cause: 'x' }],
    ['a reopen without a device that is not skipped', { step: 'reopen' }],
    ['a device that is no text', { device: 4 }],
    ['a device that is a name', { device: 'machine.example' }],
    ['a device without a number from 1', { device: 'runner-0' }],
    ['a device number that is too long', { device: 'runner-1000' }],
  ])('shows %s as not readable under its number', (_name, change) => {
    expect(parse(record(change))).toEqual({ rows: [{ n: 1, record: null }], lost: 0 });
  });

  it('counts what names no usable number or request', () => {
    expect(
      parse(
        '{',
        '{"v":1}',
        `{"v":1,"v":1,"request":"${ID}"}`,
        record({ n: 0 }),
        record({ n: MAX_N + 1 }),
        record({ n: 1.5 }),
        record({ request: 'x' }),
      ),
    ).toEqual({ rows: [], lost: 7 });
  });

  it('takes the longest allowed cause and escaped characters', () => {
    const cause = 'é'.repeat(200);
    const escaped = JSON.stringify(record({ state: 'failed', cause })).replaceAll('é', '\\u00e9');
    expect(parse(escaped).rows[0]!.record?.cause).toBe(cause);
  });
});

interface Case {
  readonly name: string;
  readonly head?: Readonly<Record<string, string>>;
  readonly lines: readonly (string | object)[];
  readonly steps: readonly (readonly [number, boolean])[];
  readonly lost: number;
  readonly flow: string | null;
  readonly why: string | null;
}
interface Shared {
  readonly request: string;
  readonly other: string;
  readonly now: string;
  readonly head: Readonly<Record<string, string>>;
  readonly record: object;
  readonly cases: readonly Case[];
}
const shared = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/release/rollout-status.json'), 'utf8')) as Shared;
const filled = (text: string) => text.replaceAll('$ID', shared.request).replaceAll('$OTHER', shared.other);

describe('the cases shared with the agent tool', () => {
  it.each(shared.cases.map((item) => [item.name, item] as const))('reads %s', (_name, item) => {
    const lines = item.lines.map((line, index) =>
      typeof line === 'string' ? line : JSON.stringify({ ...shared.record, n: index + 1, ...line }),
    );
    const head = Object.entries({ ...shared.head, ...item.head }).map(([name, value]) => `${name} ${value}`);
    const text = filled(['dfx-deploy-status-v1', ...head, ...lines, ''].join('\n'));
    if (item.flow === null) {
      expect(() => parseStatus(text)).toThrow();
      return;
    }
    const { records, flow } = reportOf(text, shared.request, Date.parse(shared.now));
    expect(records.rows.map((row) => [row.n, row.record !== null])).toEqual(item.steps);
    expect([flow.kind, records.lost, flow.why]).toEqual([
      item.flow,
      item.lost,
      item.why === null ? null : filled(item.why),
    ]);
  });
});

describe('what the records together say', () => {
  const flow = (...lines: object[]) => flowOf(parse(...lines));
  const failed = { state: 'failed', cause: 'x' };
  const refused = { state: 'not_permitted', cause: 'Not available: x' };
  it('names each state of the flow', () => {
    expect(flow(record(), record({ n: 2, step: 'hub', ...running }))).toMatchObject({ kind: 'running', at: { n: 2 } });
    expect(flow(record(), record({ n: 2, step: 'hub' }))).toMatchObject({ kind: 'between', at: { n: 2 } });
    expect(flow(record({ step: 'hub' }), record({ n: 2, step: 'done' }))).toEqual({
      kind: 'finished',
      at: null,
      why: null,
    });
    expect(flow(record(refused), record({ n: 2, step: 'done' }))).toMatchObject({ kind: 'ended_faulty', at: { n: 1 } });
  });

  it('keeps running until the end is written, also after a step that did not succeed', () => {
    const next = record({ n: 2, step: 'reopen', device: 'runner-1', ...running });
    for (const fault of [failed, refused])
      expect(flow(record(fault), next)).toMatchObject({ kind: 'running_faulty', at: { n: 1 } });
  });

  it('names the step at which it stopped, or the end when no other step failed', () => {
    const none = record({ n: 2, step: 'reopen', state: 'skipped', cause: 'x' });
    expect(flow(record(failed), none, record({ n: 3, step: 'done', ...failed }))).toMatchObject({
      kind: 'stopped',
      at: { n: 1 },
    });
    expect(flow(record(), record({ n: 2, step: 'done', ...refused }))).toMatchObject({ kind: 'stopped', at: { n: 2 } });
  });

  it('says that a request was refused before the start only for a single failed end', () => {
    expect(flow(record({ step: 'done', ...failed }))).toMatchObject({ kind: 'refused', at: { cause: 'x' } });
    expect(flow(record({ step: 'done', ...refused })).kind).toBe('stopped');
    expect(flow(record({ n: 2, step: 'done', ...failed })).kind).toBe('stopped');
    expect(flow(record({ n: 0 }), record({ step: 'done', ...failed })).kind).toBe('stopped');
  });

  it('never calls an incomplete rollout finished', () => {
    const incomplete = { state: 'not_permitted', cause: 'Incomplete: the devices are not updated yet' };
    expect(flow(record(), record({ n: 2, step: 'done', ...incomplete }))).toMatchObject({
      kind: 'incomplete',
      at: { n: 2 },
    });
    // the words mean that only at the end
    expect(flow(record({ step: 'hub', ...incomplete })).kind).toBe('running_faulty');
  });

  it('never says finished or running while a record is not readable, but still says that it stopped', () => {
    expect(flow(record({ v: 2 }), record({ n: 2, step: 'done' })).kind).toBe('unclear');
    expect(flow(record({ n: 0 }), record(running)).kind).toBe('unclear');
    const lostOnly: Records = { rows: [], lost: 1 };
    expect(flowOf(lostOnly).kind).toBe('unclear');
    expect(flow(record({ v: 2 }), record({ n: 2, step: 'done', ...failed })).kind).toBe('stopped');
  });

  it('takes several devices, the first one as the canary only, and no record that is missing or stands twice', () => {
    const on = (n: number, step: string, unit: number) => record({ n, step, device: `runner-${unit}` });
    const end = (n: number) => record({ n, step: 'done' });
    const hub = record({ n: 3, step: 'hub' });
    expect(flow(on(1, 'pause', 1), on(2, 'pause', 2), hub, on(4, 'canary', 1), on(5, 'device', 2), end(6)).kind).toBe(
      'finished',
    );
    expect(flow(on(1, 'canary', 1), on(2, 'device', 1), end(3)).kind).toBe('unclear');
    expect(flow(on(1, 'pause', 1), on(2, 'pause', 1), end(3)).kind).toBe('unclear');
    expect(flow(record(), end(3)).kind).toBe('unclear');
    expect(flow(end(1), record({ n: 2 })).kind).toBe('unclear');
  });
});

describe('the read', () => {
  async function world() {
    const t = await taskWorld();
    t.clock.now = NOW;
    const hub = new TargetsHub(t.client, t.wg, t.me.id);
    const by = await device();
    const store = async (on: Device = by, target = 'agent-core/agent-hub') => {
      const draft = { label: 'Hub', repository: 'DFXswiss/agent', target, deviceSig: on.line, ask: [] };
      const prepared = await prepareTarget({ ...draft, deviceKem: b64uEncode(on.kem.publicKey) }, T0);
      return storeTarget(t.context, t.org, t.wg, await sealTarget(t.context, t.org, t.wg, prepared));
    };
    const order = (state = 'ordered', id = ID) =>
      hub.approvals.unshift({ request_id: id, pull: 2274, approvals: [], count: 0, state, merge_request: null });
    const report = async (target: { id: string; readerKem: Uint8Array }, text: string, signer: Device = by) =>
      hub.append(
        target.id,
        await sealEntry(
          header('status', { deployed: '' }, target.id),
          { sig: await signer.sign(text, NS_STATUS), text, v: 1 },
          { reader: target.readerKem } as never,
        ),
      );
    const read = (before: Awaited<ReturnType<typeof readRollout>> = null) =>
      readRollout(t.context, t.org, t.wg, 2274, before);
    return { t, hub, store, order, report, read };
  }

  it('reads nothing of the mailbox before a request is ordered, and picks no target the hub does not name', async () => {
    const made = await world();
    expect(await made.read()).toBeNull();
    made.order('open');
    made.order('void', OTHER);
    await made.store();
    expect(await made.read()).toBeNull();
    made.order();
    made.hub.bound = null;
    const calls = made.t.client.calls.length;
    expect(await made.read()).toMatchObject({ requestId: ID, target: null, status: null, flow: { kind: 'unbound' } });
    expect(made.t.client.calls).toHaveLength(calls + 1);
    // an older hub names none
    const route = `GET /v1/workgroups/${made.t.wg}/release-approvals`;
    made.t.client.on(route, () => ({ requests: made.hub.approvals }));
    expect((await made.read())!.flow.kind).toBe('unbound');
    for (const answer of [{ requests: [], target: 'x' }, { target: null }, []]) {
      made.t.client.on(route, () => answer);
      await expect(made.read()).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('takes the steps of the bound target only, never of a newer one a member added with an own key', async () => {
    const made = await world();
    const bound = await made.store();
    made.order();
    await made.report(bound, statusText(record(running)));
    const stranger = await device('stranger');
    const other = await made.store(stranger);
    await made.report(other, statusText(record({ step: 'hub' }), record({ n: 2, step: 'done' })), stranger);
    made.hub.bound = bound.id;
    const first = (await made.read())!;
    expect([first.target!.id, first.flow.kind]).toEqual([bound.id, 'running']);
    // another target bound later is read from its start
    made.hub.bound = other.id;
    const second = (await made.read(first))!;
    expect([second.target!.id, second.flow.kind, isOver(second)]).toEqual([other.id, 'finished', true]);
    expect(isOver({ ...second, cut: true })).toBe(false);
  });

  it('says that a bound target does not open here or is not the one of the release', async () => {
    const made = await world();
    made.order();
    await made.store(undefined, 'other/target');
    expect(await made.read()).toMatchObject({ target: null, flow: { kind: 'unopened' } });
    const target = await made.store();
    made.hub.row(target.id).record = {};
    expect(await made.read()).toMatchObject({ target: null, flow: { kind: 'unopened' } });
  });

  it('names a rollout that still goes on in a report over five hours old', async () => {
    const made = await world();
    const target = await made.store();
    made.order();
    await made.report(target, statusText(record(running)));
    const first = (await made.read())!;
    expect(first.flow.kind).toBe('running');
    made.t.clock.now += STALE_MS;
    expect((await made.read(first))!.flow.kind).toBe('stale');
  });

  it('says that a report is older than the last approval, which it does not count yet', async () => {
    const made = await world();
    const target = await made.store();
    made.order();
    const request = made.hub.approvals[0] as { approvals: object[]; count: number };
    const at = (time: string) => ({ fingerprint: `SHA256:${'A'.repeat(43)}`, person_id: made.t.me.id, at: time });
    Object.assign(request, { approvals: [at('2026-12-19T09:30:00.001Z')], count: 1 });
    expect((await made.read())!.beforeApproval).toBe(false);
    await made.report(target, statusText(`rejected ${ID} 1 of 2 keys`));
    expect(await made.read()).toMatchObject({ beforeApproval: true, flow: { kind: 'waiting' } });
    request.approvals = [at('2026-12-19T09:30:00.000Z')];
    expect((await made.read())!.beforeApproval).toBe(false);
  });

  it("follows the device's newest signed status, and never takes one another key signed", async () => {
    const made = await world();
    const target = await made.store();
    made.order();
    const silent = (await made.read())!;
    expect(silent).toMatchObject({ requestId: ID, seq: 0, cut: false, status: null, flow: { kind: 'unreported' } });
    await made.report(target, statusText(record(running)));
    const first = (await made.read(silent))!;
    expect(first.flow).toMatchObject({ kind: 'running', at: { n: 1 } });
    await made.report(target, statusText(record({ state: 'failed' })), await device('stranger'));
    const same = (await made.read(first))!;
    // the stranger's entry was read and dropped: the device's own status stays
    expect(same.seq).toBe(2);
    expect(same.flow.kind).toBe('running');
    await made.report(target, statusText(record({ step: 'hub' }), record({ n: 2, step: 'done' })));
    const done = (await made.read(same))!;
    expect(done.flow.kind).toBe('finished');
    // a repeated read goes on from the last entry read; the target is read once (and once when it was stored)
    const reads = made.t.client.calls.map((call) => call.target).filter((path) => path.includes('/entries?'));
    expect(reads.map((path) => /after=(\d+)/.exec(path)![1])).toEqual(['0', '0', '1', '2']);
    expect(made.t.client.of(`GET /v1/deploy-targets/${target.id}`)).toHaveLength(2);
    expect(made.t.client.of(`GET /v1/workgroups/${made.t.wg}/deploy-targets`)).toHaveLength(0);
    // another request ordered later starts anew and shows nothing of the earlier one
    made.order('ordered', OTHER);
    expect(await made.read(done)).toMatchObject({ requestId: OTHER, flow: { kind: 'other_release' } });
  });
});
