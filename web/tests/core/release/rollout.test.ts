// The rollout records in the device's signed status (ADR-1821 section 11, `core/release/rollout.ts`): the exact form of
// a record, what replaces and what is ignored, what is shown as not readable, that the gate's own reader ignores the
// records, what the records together say, and the read through the simulated hub with the device's real signature.
import { describe, expect, it } from 'vitest';
import { sealEntry } from '../../../src/core/deploy/mailbox';
import { parseStatus } from '../../../src/core/deploy/request';
import { NS_STATUS } from '../../../src/core/deploy/sshsig';
import { prepareTarget, sealTarget, storeTarget } from '../../../src/core/deploy/targets';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { flowOf, MAX_N, parseRollout, readRollout, type Records } from '../../../src/core/release/rollout';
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
      record({ n: 2, step: 'backup', state: 'skipped', device: 'unit 1', cause: 'kept "as is"' }),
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
    expect(found.rows[1]!.record).toMatchObject({ state: 'skipped', device: 'unit 1', cause: 'kept "as is"' });
    for (const step of ['pause', 'backup', 'hub', 'canary', 'device', 'executor', 'reopen', 'done'])
      expect(parse(record({ step })).rows[0]!.record?.step).toBe(step);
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
    ['a cause over 200 characters', { cause: 'x'.repeat(201) }],
    ['an empty cause', { cause: '' }],
    ['a cause with a control character', { cause: 'a\u0007b' }],
    ['a device that is no text', { device: 4 }],
    ['a device over 100 characters', { device: 'x'.repeat(101) }],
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
    const escaped = JSON.stringify(record({ cause })).replaceAll('é', '\\u00e9');
    expect(parse(escaped).rows[0]!.record?.cause).toBe(cause);
  });
});

describe('what the records together say', () => {
  const flow = (...lines: object[]) => flowOf(parse(...lines));
  it('names each state of the flow', () => {
    expect(flow()).toEqual({ kind: 'unreported', at: null });
    expect(flow(record(), record({ n: 2, step: 'hub', ...running }))).toMatchObject({ kind: 'running', at: { n: 2 } });
    expect(flow(record(), record({ n: 2, step: 'hub' }))).toMatchObject({ kind: 'between', at: { n: 2 } });
    expect(flow(record(), record({ n: 2, step: 'done' }))).toEqual({ kind: 'finished', at: null });
    expect(flow(record({ state: 'failed' }))).toMatchObject({ kind: 'stopped', at: { n: 1 } });
    // a later step does not hide that an earlier one stopped the flow
    expect(flow(record({ state: 'not_permitted' }), record({ n: 2, step: 'reopen' }))).toMatchObject({
      kind: 'stopped',
      at: { n: 1, state: 'not_permitted' },
    });
    expect(flow(record({ state: 'failed' }), record({ n: 2, step: 'done' }))).toMatchObject({
      kind: 'ended_faulty',
      at: { n: 1 },
    });
  });

  it('never says finished or running while a record is not readable, but still says that it stopped', () => {
    expect(flow(record({ v: 2 }), record({ n: 2, step: 'done' })).kind).toBe('unclear');
    expect(flow(record({ n: 0 }), record(running)).kind).toBe('unclear');
    const lostOnly: Records = { rows: [], lost: 1 };
    expect(flowOf(lostOnly).kind).toBe('unclear');
    expect(flow(record({ v: 2 }), record({ n: 2, state: 'failed' })).kind).toBe('stopped');
  });
});

describe('the read', () => {
  async function world() {
    const t = await taskWorld();
    t.clock.now = NOW;
    const hub = new TargetsHub(t.client, t.wg, t.me.id);
    const by = await device();
    const prepared = await prepareTarget(
      {
        label: 'Hub',
        repository: 'DFXswiss/agent',
        target: 'agent-core/agent-hub',
        deviceSig: by.line,
        deviceKem: b64uEncode(by.kem.publicKey),
        ask: [],
      },
      T0,
    );
    const store = async () => storeTarget(t.context, t.org, t.wg, await sealTarget(t.context, t.org, t.wg, prepared));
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

  it('reads nothing of the mailbox before a request is ordered, and nothing without a release target', async () => {
    const made = await world();
    expect(await made.read()).toBeNull();
    made.order('open');
    made.order('void', OTHER);
    expect(await made.read()).toBeNull();
    expect(made.t.client.of(`GET /v1/workgroups/${made.t.wg}/deploy-targets`)).toHaveLength(0);
    made.order();
    expect(await made.read()).toBeNull();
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
    await made.report(target, statusText(record(), record({ n: 2, step: 'done' })));
    const done = (await made.read(same))!;
    expect(done.flow.kind).toBe('finished');
    // a repeated read goes on from the last entry read, and the target is listed once
    const reads = made.t.client.calls.map((call) => call.target).filter((path) => path.includes('/entries?'));
    expect(reads.map((path) => /after=(\d+)/.exec(path)![1])).toEqual(['0', '0', '1', '2']);
    expect(made.t.client.of(`GET /v1/workgroups/${made.t.wg}/deploy-targets`)).toHaveLength(1);
    // another request ordered later starts anew and shows nothing of the earlier one
    made.order('ordered', OTHER);
    expect(await made.read(done)).toMatchObject({ requestId: OTHER, flow: { kind: 'unreported' } });
  });
});
