// The acts of a person on GitHub (ADR-3726, `core/personacts/acts.ts`, `core/release/releaseOwn.ts`): the closed lists and
// bodies against their contracts, the request sealed to the central executor alone, the strict answers, the refusal that
// names what is open now, the account named from the person's own record and proven by GitHub, the node ID and the merge
// methods (ADR-3819), and the merge of a release with its approval.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type Envelope, openRequest } from '../../../src/core/crypto/request';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  ACT_FAILURES,
  ACT_OUTCOMES,
  ACTS,
  allowedMethods,
  askedOf,
  askPull,
  loadAct,
  loadActs,
  loadRuns,
  nameAccount,
  nameAccountId,
  openConditions,
  type Order,
  orderAct,
  readAccount,
  PERSON_ACT,
  PROOF_MS,
  proveAccount,
  ROLES,
  sealAct,
} from '../../../src/core/personacts/acts';
import type { Signed } from '../../../src/core/release/releaseApproval';
import { sealRelease } from '../../../src/core/release/releaseOwn';
import { checkResponseBody, validRequestBody } from '../../../src/core/requests/bodies';
import { deviceKeys, devicesFor } from '../../../src/core/requests/client';
import { setLog } from '../../../src/core/store/slices/orgs';
import { WEB_DIR } from '../../helpers';
import { actor } from '../log/world';
import { taskWorld } from '../tasks/world';
import {
  ACT_ID,
  actRow,
  connectAccount,
  actsPage,
  actsRoute,
  askedAct,
  HEAD,
  NODE,
  outside,
  PULL,
  pullsRoute,
  right,
  run,
  runsRoute,
  shortActs,
  unreadPage,
  withExecutor,
  withProof,
} from './acts-hub';

const contract = (name: string) => JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts', name), 'utf8')) as unknown;

const MERGE: Order = { act: 'merge', ...PULL, base: 'develop', head_sha: HEAD, method: 'squash' };
const NONE = {
  number: null,
  base: null,
  head_sha: null,
  method: null,
  run_id: null,
  workflow: null,
  branch: null,
  node_id: null,
  approval: null,
};
const NO_PULL = { number: null, base: null, head_sha: null, method: null, node_id: null };
const APPROVAL = { text: 'dfx-agent-release-v1\n', signature: 'sig', key: 'A'.repeat(87) };

describe('the bodies of github.person_act', () => {
  const pull = { ...NONE, repo: 'dfxswiss/agent', number: 1, base: 'main', head_sha: HEAD };
  const merge = { ...pull, act: 'merge', method: 'merge' };
  const takes = (body: unknown, followUp = false) => validRequestBody(PERSON_ACT, body as never, followUp);

  it('match the closed lists of the contracts', () => {
    const { $defs } = contract('common.json') as { $defs: Record<string, { enum: string[] }> };
    expect([...ACT_OUTCOMES]).toEqual($defs.person_act_outcome!.enum);
    const { properties } = contract('requests/github.person_act.request.json') as {
      properties: { act: { enum: string[] } };
    };
    // the rollout writes nothing on GitHub, so it is no request
    expect(ACTS.filter((act) => act !== 'rollout')).toEqual(properties.act.enum);
    expect(ACT_FAILURES).not.toContain('done');
    expect(ROLES.at(-1)).toBe('admin');
  });

  it('take exactly the fields of each act', () => {
    expect(takes(merge)).toBe(true);
    expect(takes({ ...merge, approval: APPROVAL })).toBe(true);
    // the node ID binds the one draft the executor may mark ready: always there for Ready
    expect(takes({ ...merge, node_id: NODE })).toBe(true);
    expect(takes({ ...pull, act: 'ready', node_id: NODE })).toBe(true);
    for (const act of ['approve', 'close', 'reopen']) expect(takes({ ...pull, act })).toBe(true);
    const repo = 'dfxswiss/agent';
    expect(takes({ ...NONE, act: 'rerun', repo, run_id: 7 })).toBe(true);
    expect(takes({ ...NONE, act: 'rerun', repo, run_id: 7, failed_only: true })).toBe(true);
    expect(takes({ ...NONE, act: 'dispatch', repo, workflow: 'ci.yml', branch: 'develop' })).toBe(true);
    expect(takes(merge, true)).toBe(false);
    for (const bad of [
      { ...merge, method: null },
      { ...merge, method: 'octopus' },
      { ...merge, repo: 'DFXswiss/agent' },
      { ...merge, head_sha: 'x' },
      { ...merge, number: 0 },
      { ...merge, run_id: 7 },
      { ...merge, failed_only: true },
      { ...NONE, act: 'rerun', repo, run_id: 7, failed_only: false },
      { ...merge, more: 1 },
      { ...merge, act: 'rollout' },
      { ...merge, approval: { ...APPROVAL, key: 'x' } },
      { ...merge, approval: { text: 'a' } },
      { ...merge, approval: 'yes' },
      { ...pull, act: 'ready', node_id: NODE, approval: APPROVAL },
      { ...pull, act: 'ready' },
      { ...pull, act: 'close', node_id: NODE },
      { ...merge, node_id: 'not a node' },
      { ...merge, node_id: undefined },
      { ...NONE, act: 'dispatch', repo, workflow: 'ci', branch: 'develop' },
    ])
      expect(takes(bad)).toBe(false);
  });

  it('answer with one outcome of the list', () => {
    const accepts = (value: unknown) => checkResponseBody(PERSON_ACT, value) !== null;
    for (const outcome of ACT_OUTCOMES) expect(accepts({ step: 'done', outcome })).toBe(true);
    expect(accepts({ step: 'done', outcome: 'done', login: 'octo-user' })).toBe(true);
    expect(accepts({ step: 'done', outcome: 'done', login: '../x' })).toBe(false);
    expect(accepts({ step: 'done', outcome: 'merged' })).toBe(false);
    expect(accepts({ step: 'progress', outcome: 'done' })).toBe(false);
  });
});

describe('an order', () => {
  it('is sealed to the central executor and posted with every condition passed over', async () => {
    const t = await taskWorld();
    const { device } = await withExecutor(t);
    t.client.on(`POST ${actsRoute(t)}`, () => ({ act: actRow(t.me.id, { passed_over: ['checks_red'] }) }));
    const made = await orderAct(t.context, t.org, MERGE, ['checks_red'], { node: NODE, account: 42 });
    expect(made).toMatchObject({ act: 'merge', state: 'waiting', passed_over: ['checks_red'] });
    expect(t.client.calls.map(({ method, target }) => `${method} ${target}`)).toEqual([
      `GET /v1/me/devices?purpose=person_act&org=${t.org}`,
      `POST ${actsRoute(t)}`,
    ]);
    const { request, ...body } = t.client.of(`POST ${actsRoute(t)}`)[0]!.body as { request: Envelope };
    expect(body).toEqual({ ...MERGE, passed_over: ['checks_red'], account_id: 42 });
    expect(request.header).toMatchObject({ kind: PERSON_ACT, device: device.id });
    const plain = await openRequest(device.identity.kem, request, t.me.identity.sigPublic());
    // the hub gets the act without its node ID, which only the sealed body names
    expect(JSON.parse(fromUtf8(plain))).toEqual({ ...NONE, ...MERGE, repo: 'dfxswiss/agent', node_id: NODE });
  });

  it('names the node ID for a merge and Ready alone', async () => {
    const t = await taskWorld();
    const { device } = await withExecutor(t);
    const { method: _method, ...pull } = MERGE as Order & { readonly method: string };
    const sealed = async (act: string) => {
      const envelope = await sealAct(t.context, { org: t.org }, { ...pull, act } as Order, { node: NODE });
      const plain = await openRequest(device.identity.kem, envelope!, t.me.identity.sigPublic());
      return (JSON.parse(fromUtf8(plain)) as { node_id: unknown }).node_id;
    };
    expect(await sealed('ready')).toBe(NODE);
    expect(await sealed('close')).toBeNull();
  });

  it('goes to nobody without an online central executor whose keys the log confirms', async () => {
    const t = await taskWorld();
    const { row } = await withExecutor(t, { online: false });
    await expect(orderAct(t.context, t.org, MERGE, [])).rejects.toMatchObject({ code: 'no_device' });
    // an own device of the person is no central executor
    t.client.on('GET /v1/me/devices', () => ({ devices: [{ ...row, online: true }] }));
    expect(await sealAct(t.context, { org: t.org }, MERGE)).toBeNull();
    const unknown = '00000000-0000-7000-8000-000000000001';
    t.client.on('GET /v1/me/devices', () => ({
      devices: [{ ...row, online: true, device_id: unknown }],
      central: [unknown],
    }));
    expect(await sealAct(t.context, { org: t.org }, MERGE)).toBeNull();
    expect(t.client.of(`POST ${actsRoute(t)}`)).toHaveLength(0);
  });

  it('refuses an answer out of form or of another act', async () => {
    const t = await taskWorld();
    await withExecutor(t);
    for (const answer of [
      null,
      {},
      { act: actRow(t.me.id, { act: 'close' }) },
      { act: actRow('x') },
      { act: actRow(t.me.id, { state: 'open' }) },
      { act: actRow(t.me.id, { outcome: 'Not A Code' }) },
      { act: actRow(t.me.id, { passed_over: [''] }) },
      { act: actRow(t.me.id, { created_at: 'now' }) },
    ]) {
      t.client.on(`POST ${actsRoute(t)}`, () => answer);
      await expect(orderAct(t.context, t.org, MERGE, [])).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('names what is open now from the refusal of a list that left something out', () => {
    const refusal = (detail: unknown) => new HubError('conflict', 409, detail as never);
    const open_conditions = ['checks_red'];
    expect(openConditions(refusal({ reason: 'conditions_changed', open_conditions }))).toEqual(open_conditions);
    expect(openConditions(refusal({ reason: 'conditions_changed', open_conditions: 'all' }))).toBeNull();
    expect(openConditions(refusal({ reason: 'stale_head', open_conditions }))).toBeNull();
    expect(openConditions(new HubError('conflict', 409))).toBeNull();
    expect(openConditions(new Error('conflict'))).toBeNull();
  });

  it('names the methods the repository allows from the refusal of another one', () => {
    const refusal = (detail: unknown) => new HubError('conflict', 409, detail as never);
    const allowed_methods = ['merge', 'rebase'];
    expect(allowedMethods(refusal({ reason: 'method_not_allowed', allowed_methods }))).toEqual(allowed_methods);
    for (const odd of [[], ['octopus'], 'merge', undefined])
      expect(allowedMethods(refusal({ reason: 'method_not_allowed', allowed_methods: odd }))).toBeNull();
    expect(allowedMethods(refusal({ reason: 'stale_head', allowed_methods }))).toBeNull();
    expect(allowedMethods(new Error('conflict'))).toBeNull();
  });
});

describe('an act an agent asks for', () => {
  it('is the order of its kind with what it passes over', () => {
    const { passed_over: over, ...merge } = askedAct();
    expect(askedOf({ ...merge, passed_over: over })).toEqual({
      order: { act: 'merge', repo: merge.repo, number: 41, base: 'develop', head_sha: HEAD, method: 'squash' },
      over,
      node: NODE,
      account: 42,
    });
    // an agent that names no node ID says so
    expect(askedOf(askedAct({ node_id: null }))?.node).toBeNull();
    const run = askedAct({ ...NO_PULL, act: 'rerun', run_id: 7, passed_over: [] });
    expect(askedOf(run)?.order).toEqual({ act: 'rerun', repo: merge.repo, run_id: 7 });
    expect(askedOf({ ...run, failed_only: true })?.order).toMatchObject({ failed_only: true });
    const start = askedAct({ ...NO_PULL, act: 'dispatch', workflow: 'ci.yml', branch: 'develop' });
    expect(askedOf(start)?.order).toEqual({
      act: 'dispatch',
      repo: merge.repo,
      workflow: 'ci.yml',
      branch: 'develop',
    });
  });

  it.each([
    ['no object', null],
    ['a field left out', { ...askedAct(), passed_over: undefined }],
    ['a field nobody named', { ...askedAct(), approval: null }],
    ['another act', askedAct({ act: 'rollout' })],
    ['a field of another act', askedAct({ run_id: 7 })],
    ['no head', askedAct({ head_sha: null })],
    ['no account', askedAct({ account_id: null })],
    ['a repository out of form', askedAct({ repo: 'example' })],
    ['conditions out of form', askedAct({ passed_over: [1] })],
    ['failed jobs of a merge', askedAct({ failed_only: true })],
    ['a flag out of form', askedAct({ failed_only: null })],
    ['a node ID out of form', askedAct({ node_id: 'a b' })],
    ['the node ID of another act', askedAct({ act: 'close', method: null })],
  ])('is none for %s', (_name, value) => {
    expect(askedOf(value)).toBeNull();
  });
});

describe('a pull request outside the kept repositories', () => {
  it('is named to the hub, which answers what it knows', async () => {
    const t = await taskWorld();
    t.client.on(pullsRoute(t), () => unreadPage());
    expect(await askPull(t.context, t.org, PULL, 10)).toMatchObject({ state: null, outside: { waiting: true } });
    expect(t.client.of(pullsRoute(t)).map((call) => call.body)).toEqual([{ ...PULL, conditions: 10 }]);
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ outside: outside() }));
    expect(await loadActs(t.context, t.org, PULL)).toMatchObject({ state: 'open', outside: { outcome: 'read' } });
  });

  it('is none for a hub that does not name the read yet', async () => {
    const t = await taskWorld();
    const { outside: _none, ...older } = actsPage();
    t.client.on(`GET ${actsRoute(t)}`, () => older);
    expect(await loadActs(t.context, t.org, PULL)).toMatchObject({ state: 'open', outside: null });
    // one that refuses every method a rule excludes names none
    const { ruled: _ruled, ...read } = outside();
    t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ outside: read }));
    expect(await loadActs(t.context, t.org, PULL)).toMatchObject({ outside: { methods: read.methods, ruled: [] } });
  });

  it('is null for an organization that is not theirs, and every other refusal is said', async () => {
    const t = await taskWorld();
    const refuse = (code: string, status: number) =>
      t.client.on(pullsRoute(t), () => {
        throw new HubError(code, status);
      });
    refuse('not_found', 404);
    expect(await askPull(t.context, t.org, PULL, 10)).toBeNull();
    refuse('rate_limited', 429);
    await expect(askPull(t.context, t.org, PULL, 10)).rejects.toMatchObject({ code: 'rate_limited' });
    t.client.on(pullsRoute(t), () => ({}));
    await expect(askPull(t.context, t.org, PULL, 10)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('the page of a pull request', () => {
  it('is read by its address, null for one the organization does not keep', async () => {
    const t = await taskWorld();
    expect(await loadActs(t.context, t.org, PULL)).toBeNull();
    const kept = actsPage({
      release_wg: t.wg,
      newest: [actRow(t.me.id, { state: 'done', outcome: 'done', outcome_at: '2026-12-28T10:00:01.000Z' })],
    });
    t.client.on(`GET ${actsRoute(t)}`, () => kept);
    expect(await loadActs(t.context, t.org, PULL)).toEqual(kept);
    expect(t.client.calls.at(-1)!.target).toBe(`${actsRoute(t)}?repo=DFXswiss%2Fagent&number=2274`);
    t.client.on(`GET ${actsRoute(t)}`, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(loadActs(t.context, t.org, PULL)).rejects.toMatchObject({ status: 503 });
  });

  it('holds of what an act passed over the first ones the reader asked for, with the number of all', async () => {
    const t = await taskWorld();
    const over = ['draft', 'checks_red', 'review2_missing'];
    const page = actsPage({ newest: [actRow(t.me.id, { passed_over: over })] });
    t.client.on(`GET ${actsRoute(t)}`, (_body, target) => shortActs(page, target));
    const [first] = (await loadActs(t.context, t.org, PULL, 2))!.newest;
    expect(first).toMatchObject({ passed_over: over.slice(0, 2), passed_over_total: 3 });
    expect(t.client.calls.at(-1)!.target).toBe(`${actsRoute(t)}?repo=DFXswiss%2Fagent&number=2274&conditions=2`);
    const [whole] = (await loadActs(t.context, t.org, PULL))!.newest;
    expect(whole).toMatchObject({ passed_over: over });
    expect(whole!.passed_over_total).toBeUndefined();
    // a number below the list, or none
    for (const total of [1, null, '3']) {
      const newest = [actRow(t.me.id, { passed_over: over, passed_over_total: total })];
      t.client.on(`GET ${actsRoute(t)}`, () => actsPage({ newest }));
      await expect(loadActs(t.context, t.org, PULL, 10)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it.each([
    ['no object', null],
    ['another repository', { repo: 'dfxswiss/app' }],
    ['another number', { number: 1 }],
    ['another state', { state: 'draft' }],
    ['no draft flag', { draft: null }],
    ['no base', { base: '' }],
    ['no head branch', { head: undefined }],
    ['no head commit', { head_sha: 'x' }],
    ['a node ID out of form', { node_id: 'a b' }],
    ['no word on the node ID', { node_id: undefined }],
    ['an unknown role', { right: right({ role: 'owner' }) }],
    ['an account of no number', { right: right({ account_id: 'x' }) }],
    ['an unknown reason of the right', { right: right({ reason: 'odd' }) }],
    ['no acts', { acts: null }],
    ['an unknown act', { acts: [{ act: 'delete', refusal: null, conditions: [] }] }],
    ['an act without its conditions', { acts: [{ act: 'merge', refusal: null }] }],
    ['a workgroup out of form', { release_wg: 'x' }],
    ['no newest acts', { newest: {} }],
    ['a newest act out of form', { newest: [{}] }],
    ['a read out of form', { outside: outside({ outcome: 'gone' }) }],
    ['an unknown merge method', { outside: outside({ methods: ['octopus'] }) }],
    ['a list of no merge method', { outside: outside({ methods: [] }) }],
    ['a proposed method out of form', { outside: outside({ method: 'octopus' }) }],
    ['an unknown method a rule excludes', { outside: outside({ ruled: ['octopus'] }) }],
    ['no list of the methods a rule excludes', { outside: outside({ ruled: null }) }],
    ['a kept pull request without facts', { ...unreadPage(), outside: null }],
    ['a read one without facts', { ...unreadPage(), outside: outside() }],
  ])('refuses %s', async (_name, change) => {
    const t = await taskWorld();
    t.client.on(`GET ${actsRoute(t)}`, () => (change === null ? null : actsPage(change)));
    await expect(loadActs(t.context, t.org, PULL)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('one act', () => {
  it('is read by its ID, and an answer of another one is refused', async () => {
    const t = await taskWorld();
    const made = actRow(t.me.id, { act: 'rerun', head_sha: null, state: 'done', outcome: 'done' });
    const route = `GET ${actsRoute(t)}/${ACT_ID}`;
    t.client.on(route, () => ({ act: made }));
    expect(await loadAct(t.context, t.org, ACT_ID)).toEqual(made);
    for (const answer of [null, { act: null }, { act: { ...made, id: ACT_ID.replace(/e1$/, 'e2') } }]) {
      t.client.on(route, () => answer);
      await expect(loadAct(t.context, t.org, ACT_ID)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('the runs of a branch', () => {
  it('are read with the workflows of the repository', async () => {
    const t = await taskWorld();
    const going = run({ id: 78, workflow: null, status: 'in_progress', conclusion: null });
    t.client.on(runsRoute(t), () => ({ runs: [run(), going], workflows: [{ workflow: 'ci.yml' }] }));
    expect(await loadRuns(t.context, t.org, 'dfxswiss/agent', 'a/b')).toEqual({
      runs: [run(), going],
      workflows: ['ci.yml'],
    });
    expect(t.client.calls.at(-1)!.target).toContain('?repo=dfxswiss%2Fagent&branch=a%2Fb');
  });

  it.each([
    ['no object', null],
    ['no runs', { workflows: [] }],
    ['a run out of form', { runs: [run({ status: 'Odd!' })], workflows: [] }],
    ['no workflows', { runs: [] }],
    ['a workflow out of form', { runs: [], workflows: [{ workflow: '../x' }] }],
  ])('refuse %s', async (_name, answer) => {
    const t = await taskWorld();
    t.client.on(runsRoute(t), () => answer);
    await expect(loadRuns(t.context, t.org, 'dfxswiss/agent', 'a')).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('the account', () => {
  const ROUTE = 'GET /v1/me/credentials/github';

  it('is named from the sealed record of the person, by its number alone', async () => {
    const t = await taskWorld();
    await connectAccount(t);
    expect(await readAccount(t.context)).toEqual({ id: 42, login: 'octo-cat' });
    expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(0);
    await nameAccountId(t.context, 42);
    expect(t.client.of('PUT /v1/me/github-account').map((call) => call.body)).toEqual([{ account_id: 42 }]);
    expect(JSON.stringify(t.client.calls)).not.toContain('gho_');
  });

  it('is none of the person where an operator installed it, so the hub is told none', async () => {
    const t = await taskWorld();
    await connectAccount(t, 'operator');
    expect(await readAccount(t.context)).toBeNull();
    await nameAccount(t.context);
    expect(t.client.of('PUT /v1/me/github-account')).toHaveLength(0);
    // the one the person connected themselves is named
    await connectAccount(t);
    await nameAccount(t.context);
    expect(t.client.of('PUT /v1/me/github-account').map((call) => call.body)).toEqual([{ account_id: 42 }]);
  });

  it('is kept with its reason where the hub does not take it, until an attempt succeeds', async () => {
    // red on the old state: the start of the app dropped the refusal
    const t = await taskWorld();
    await connectAccount(t);
    t.client.on('PUT /v1/me/github-account', () => {
      throw new HubError('forbidden', 403);
    });
    await nameAccount(t.context);
    const failed = () => t.store.getState().followups.failed;
    expect(failed()).toMatchObject([{ id: 'account', kind: 'account', code: 'forbidden' }]);
    t.client.on('PUT /v1/me/github-account', () => ({}));
    await failed()[0]!.again();
    expect(failed()).toEqual([]);
    expect(t.client.of('PUT /v1/me/github-account').map((call) => call.body)).toEqual([
      { account_id: 42 },
      { account_id: 42 },
    ]);
  });

  it('is none without a connection, and an unreadable record is an error', async () => {
    const t = await taskWorld();
    expect(await readAccount(t.context)).toBeNull();
    t.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(readAccount(t.context)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(ROUTE, () => 'junk');
    await expect(readAccount(t.context)).rejects.toBeDefined();
  });
});

describe('the proof of the account', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  /** What `proveAccount` comes to, with its waits run through. */
  const proven = async (t: Awaited<ReturnType<typeof taskWorld>>) => {
    vi.useFakeTimers();
    let found: boolean | null = null;
    const ended = proveAccount(t.context, { org: t.org }).then((value) => (found = value));
    while (found === null) await vi.advanceTimersByTimeAsync(PROOF_MS);
    return ended;
  };

  it("is GitHub's own word, which the central executor asks for with the sealed record", async () => {
    const t = await taskWorld();
    const { device } = await withExecutor(t);
    const taken = withProof(t, device, true);
    expect(await proven(t)).toBe(true);
    expect(taken).toEqual(['credential.check']);
    const { envelope } = t.client.of('POST /v1/device-requests')[0]!.body as { envelope: Envelope };
    const plain = await openRequest(device.identity.kem, envelope, t.me.identity.sigPublic());
    // no number is sent: the executor reads the account at GitHub
    expect(JSON.parse(fromUtf8(plain))).toEqual({ kind: 'github' });
  });

  it.each([
    ['GitHub refuses the stored sign-in', false],
    ['no answer comes in time', null],
  ])('is none when %s', async (_name, valid) => {
    const t = await taskWorld();
    const { device } = await withExecutor(t);
    withProof(t, device, valid);
    expect(await proven(t)).toBe(false);
  });

  it('is none while no central executor is online, and nothing is sent', async () => {
    const t = await taskWorld();
    await withExecutor(t, { online: false });
    expect(await proveAccount(t.context, { org: t.org })).toBe(false);
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(0);
  });

  /** An executor the verified logs do not know, which the hub orders first; it lists it in two organizations. */
  const UNCONFIRMED = '00000000-0000-7000-8000-000000000001';
  const besides = (t: Awaited<ReturnType<typeof taskWorld>>, row: Record<string, unknown>) => {
    const first = { ...row, device_id: UNCONFIRMED, online: true };
    t.client.on('GET /v1/me/devices', () => ({
      devices: [first, first, row],
      central: [UNCONFIRMED, row.device_id],
    }));
  };

  it('asks the next online executor when the keys of the preferred one are not confirmed', async () => {
    const t = await taskWorld();
    const { device, row } = await withExecutor(t);
    besides(t, row);
    expect((await devicesFor(t.context, 'person_act', { org: t.org })).preferred).toBe(UNCONFIRMED);
    withProof(t, device, true);
    expect(await proven(t)).toBe(true);
    const sent = t.client.of('POST /v1/device-requests').map((call) => (call.body as { envelope: Envelope }).envelope);
    expect(sent).toHaveLength(1);
    const plain = await openRequest(device.identity.kem, sent[0]!, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(plain))).toEqual({ kind: 'github' });
  });

  it('is none when the next executor is offline, and nothing is sent', async () => {
    const t = await taskWorld();
    const { row } = await withExecutor(t, { online: false });
    besides(t, row);
    expect(await proveAccount(t.context, { org: t.org })).toBe(false);
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(0);
  });

  it('asks no second executor after an answer of the preferred one', async () => {
    const t = await taskWorld();
    const { device, row } = await withExecutor(t);
    const second = await actor('dev-central-2');
    await t.world.admitDevice(t.me, second, [t.wg]);
    setLog(t.store, t.org, t.world.log!);
    const both = [device, second];
    // the second one could be asked as well: it is online, and the verified logs confirm its keys
    for (const { id } of both) expect(deviceKeys(t.store, id)).not.toBeNull();
    t.client.on('GET /v1/me/devices', () => ({
      devices: both.map(({ id }) => ({ ...row, device_id: id })),
      central: both.map(({ id }) => id),
    }));
    const { devices, preferred } = await devicesFor(t.context, 'person_act', { org: t.org });
    expect(devices.map((item) => item.online)).toEqual([true, true]);
    withProof(
      t,
      both.find(({ id }) => id === preferred)!,
      false,
    );
    expect(await proven(t)).toBe(false);
    expect(t.client.of('POST /v1/device-requests')).toHaveLength(1);
  });
});

describe('the merge of a release', () => {
  const POINT = new Uint8Array(65).fill(4);
  const signed = (wg: string, act: 'merge' | 'rollout' | null) =>
    ({
      wg,
      proposal: { request: { text: APPROVAL.text, pull: PULL.number, head: HEAD } },
      key: { point: POINT },
      signature: APPROVAL.signature,
      ...(act !== null && { own: { act, conditions: [], node_id: NODE } }),
    }) as unknown as Signed;

  it('carries the approval, pins the head of the text and is a merge commit into main', async () => {
    const t = await taskWorld();
    const { device } = await withExecutor(t);
    const envelope = await sealRelease(t.context, signed(t.wg, 'merge'));
    const plain = await openRequest(device.identity.kem, envelope!, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(plain))).toEqual({
      ...NONE,
      act: 'merge',
      repo: 'dfxswiss/agent',
      number: PULL.number,
      base: 'main',
      head_sha: HEAD,
      method: 'merge',
      node_id: NODE,
      approval: { ...APPROVAL, key: b64uEncode(POINT) },
    });
    expect(t.client.calls[0]!.target).toBe(`/v1/me/devices?purpose=person_act&wg=${t.wg}`);
  });

  it('is no request for a rollout, and fails without an executor', async () => {
    const t = await taskWorld();
    expect(await sealRelease(t.context, signed(t.wg, 'rollout'))).toBeNull();
    expect(await sealRelease(t.context, signed(t.wg, null))).toBeNull();
    expect(t.client.calls).toHaveLength(0);
    await withExecutor(t, { features: [] });
    await expect(sealRelease(t.context, signed(t.wg, 'merge'))).rejects.toMatchObject({ code: 'no_device' });
  });
});
