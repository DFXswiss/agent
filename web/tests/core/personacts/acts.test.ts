// The acts of a person on GitHub (ADR-3726, `core/personacts/acts.ts`, `core/release/releaseOwn.ts`): the closed lists and
// bodies against their contracts, the request sealed to the central executor alone, the strict answers, the refusal that
// names what is open now, the account named from the person's own record, and the merge of a release with its approval.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { type Envelope, openRequest } from '../../../src/core/crypto/request';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  ACT_FAILURES,
  ACT_OUTCOMES,
  ACTS,
  loadActs,
  loadRuns,
  nameAccountId,
  openConditions,
  type Order,
  orderAct,
  readAccount,
  PERSON_ACT,
  ROLES,
  sealAct,
} from '../../../src/core/personacts/acts';
import type { Signed } from '../../../src/core/release/releaseApproval';
import { sealRelease } from '../../../src/core/release/releaseOwn';
import { checkResponseBody, validRequestBody } from '../../../src/core/requests/bodies';
import { WEB_DIR } from '../../helpers';
import { taskWorld } from '../tasks/world';
import {
  actRow,
  connectAccount,
  actsPage,
  actsRoute,
  HEAD,
  NODE,
  PULL,
  right,
  run,
  runsRoute,
  withExecutor,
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
    for (const act of ['approve', 'close', 'reopen']) expect(takes({ ...pull, act })).toBe(true);
    for (const body of [merge, { ...pull, act: 'ready' }]) expect(takes({ ...body, node_id: NODE })).toBe(true);
    const repo = 'dfxswiss/agent';
    expect(takes({ ...NONE, act: 'rerun', repo, run_id: 7 })).toBe(true);
    expect(takes({ ...NONE, act: 'dispatch', repo, workflow: 'ci.yml', branch: 'develop' })).toBe(true);
    expect(takes(merge, true)).toBe(false);
    for (const bad of [
      { ...merge, method: null },
      { ...merge, method: 'octopus' },
      { ...merge, repo: 'DFXswiss/agent' },
      { ...merge, head_sha: 'x' },
      { ...merge, number: 0 },
      { ...merge, run_id: 7 },
      { ...merge, more: 1 },
      { ...merge, act: 'rollout' },
      { ...merge, approval: { ...APPROVAL, key: 'x' } },
      { ...merge, approval: { text: 'a' } },
      { ...merge, approval: 'yes' },
      { ...pull, act: 'ready', node_id: NODE, approval: APPROVAL },
      { ...pull, act: 'ready' },
      { ...pull, act: 'close', node_id: NODE },
      { ...merge, node_id: 'PR node' },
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

  it('names no node beside an act that marks nothing ready', async () => {
    const t = await taskWorld();
    const { device } = await withExecutor(t);
    const order: Order = { act: 'close', ...PULL, base: 'develop', head_sha: HEAD };
    const envelope = await sealAct(t.context, { org: t.org }, order, { node: NODE });
    const plain = await openRequest(device.identity.kem, envelope!, t.me.identity.sigPublic());
    expect(JSON.parse(fromUtf8(plain))).toMatchObject({ act: 'close', node_id: null });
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

  it.each([
    ['no object', null],
    ['another repository', { repo: 'dfxswiss/app' }],
    ['another number', { number: 1 }],
    ['another state', { state: 'draft' }],
    ['no draft flag', { draft: null }],
    ['no base', { base: '' }],
    ['no head branch', { head: undefined }],
    ['no head commit', { head_sha: 'x' }],
    ['a node ID out of form', { node_id: 'PR node' }],
    ['an unknown role', { right: right({ role: 'owner' }) }],
    ['an account of no number', { right: right({ account_id: 'x' }) }],
    ['an unknown reason of the right', { right: right({ reason: 'odd' }) }],
    ['no acts', { acts: null }],
    ['an unknown act', { acts: [{ act: 'delete', refusal: null, conditions: [] }] }],
    ['an act without its conditions', { acts: [{ act: 'merge', refusal: null }] }],
    ['a workgroup out of form', { release_wg: 'x' }],
    ['no newest acts', { newest: {} }],
    ['a newest act out of form', { newest: [{}] }],
  ])('refuses %s', async (_name, change) => {
    const t = await taskWorld();
    t.client.on(`GET ${actsRoute(t)}`, () => (change === null ? null : actsPage(change)));
    await expect(loadActs(t.context, t.org, PULL)).rejects.toMatchObject({ code: 'unavailable' });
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

  it('is none of the person where an operator installed it', async () => {
    const t = await taskWorld();
    await connectAccount(t, 'operator');
    expect(await readAccount(t.context)).toBeNull();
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
