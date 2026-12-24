// Merge requests, grants and the freeze of the web client (ADR-1660, contracts/changes/HUB-MERGE-REQUESTS.md): the forms
// it reads, the calls it makes - only the hub's routes, never GitHub -, the target it confirms and never another one,
// the reasons of the hub's refusals, and when the live progress reads again.
import { describe, expect, it } from 'vitest';
import {
  cancelRequest,
  endManager,
  listGrants,
  listManagers,
  setManager,
  listRequests,
  loadConditions,
  loadFreeze,
  loadTarget,
  mergeErrorReason,
  requestMerge,
  revokeGrant,
  setFreeze,
  setGrant,
  findRequest,
  HISTORY_PAGES,
  loadHistory,
  type MergeTarget,
} from '../../../src/core/merges/api';
import { lineOf, needsApproval } from '../../../src/core/merges/conditions';
import { FOLLOW_MS, nextReadIn, requestOf } from '../../../src/core/merges/live';
import {
  eventOfAuditRow,
  isMergeFreeze,
  isMergeGrant,
  isMergeRequest,
  type MergeRequest,
  REASONS,
  reasonKey,
  RULES,
} from '../../../src/core/merges/model';
import { changedPlaces, statesOf, treeOf, withParents } from '../../../src/core/merges/tree';
import de from '../../../src/core/i18n/lazy/merge.de.json';
import en from '../../../src/core/i18n/lazy/merge.en.json';
import { HubError } from '../../../src/core/net/signedFetch';
import type { Decision } from '../../../src/core/records/model';
import { FakeClient } from '../tasks/world';
import {
  blockedReview,
  group,
  leaf,
  metPoints,
  mixedChecks,
  pointsWith,
  type RawEntry,
  treeAnswer,
} from './tree-answers';

const ORG = '0193002d-0000-7000-8000-000000000001';
const WG = '0193002d-0000-7000-8000-000000000002';
const PERSON = '0193002d-0000-7000-8000-000000000003';
const ID = '0193002d-0000-7000-8000-000000000004';
const HEAD = 'a'.repeat(40);
const TIME = '2026-12-18T17:00:00.000Z';

const request = (changes: Partial<Record<keyof MergeRequest, unknown>> & Record<string, unknown> = {}) => ({
  id: ID,
  repo: 'dfxswiss/agent',
  number: 42,
  base: 'develop',
  head_sha: HEAD,
  actor_kind: 'user',
  actor_id: PERSON,
  origin: 'api',
  state: 'queued',
  reason: null,
  cancel_requested: false,
  created_at: TIME,
  updated_at: TIME,
  merge_sha: null,
  ...changes,
});

const grant = (changes: Record<string, unknown> = {}) => ({
  id: ID,
  person_id: PERSON,
  repo: 'dfxswiss/agent',
  base: 'develop',
  release: false,
  until: null,
  set_by: PERSON,
  set_at: TIME,
  revoked_by: null,
  revoked_at: null,
  ...changes,
});

const row = (changes: Record<string, unknown> = {}) => ({
  repo: 'dfxswiss/agent',
  number: 42,
  base: 'develop',
  head: 'feature/x',
  head_sha: HEAD,
  state: 'open',
  draft: false,
  read_at: TIME,
  ...changes,
});

const auditRow = (target: string, detail: Record<string, unknown> = {}, changes: Record<string, unknown> = {}) => ({
  seq: 1,
  at: TIME,
  actor_id: null,
  actor_kind: 'hub',
  action: 'pr.merge_request',
  result: 'ok',
  target_kind: 'merge_request',
  target_id: target,
  detail: { event: 'queued', origin: 'api', state: 'queued', reason: null, attempts: 0, ...detail },
  ...changes,
});

const context = (client: FakeClient) => ({ client, now: () => Date.parse(TIME) });
const onlyHub = (client: FakeClient) => client.calls.every((call) => call.target.startsWith('/v1/'));

describe('forms', () => {
  it('reads a request and refuses one out of form', () => {
    expect(isMergeRequest(request())).toBe(true);
    expect(isMergeRequest(request({ actor_kind: 'hub', actor_id: null, origin: 'merge_order' }))).toBe(true);
    expect(isMergeRequest(request({ state: 'merged', merge_sha: 'c'.repeat(40) }))).toBe(true);
    expect(isMergeRequest(request({ later_field: 1 }))).toBe(true);
    // a missing optional field reads as null, as in the agent tool
    const { merge_sha: _sha, reason: _reason, ...without } = request();
    expect(isMergeRequest(without)).toBe(true);
    expect(isMergeRequest({ ...without, actor_kind: 'hub', actor_id: undefined })).toBe(true);
    for (const bad of [
      request({ state: 'done' }),
      request({ merge_sha: 'c'.repeat(40) }),
      request({ actor_kind: 'hub' }),
      request({ actor_id: null }),
      request({ origin: 'github' }),
      request({ reason: 'Free text' }),
      request({ head_sha: 'a'.repeat(39) }),
      request({ number: 0 }),
      'x',
    ]) {
      expect(isMergeRequest(bad)).toBe(false);
    }
  });

  it('reads events, grants and the freeze', () => {
    expect(
      eventOfAuditRow(auditRow(ID, { state: 'refused', event: 'refused', reason: 'stale_head', attempts: 1 })),
    ).toEqual({
      at: TIME,
      event: 'refused',
      state: 'refused',
      origin: 'api',
      actorKind: 'hub',
      actorId: null,
      reason: 'stale_head',
      attempts: 1,
    });
    expect(eventOfAuditRow(auditRow(ID, {}, { actor_kind: 'user', actor_id: PERSON }))?.actorId).toBe(PERSON);
    for (const bad of [
      auditRow(ID, {}, { actor_kind: 'user' }),
      auditRow(ID, {}, { action: 'pr.merged' }),
      auditRow(ID, {}, { detail: 'x' }),
      auditRow(ID, { state: 'merged_on_github' }),
      auditRow(ID, { origin: 'github' }),
      auditRow(ID, { attempts: -1 }),
      auditRow(ID, { reason: 'Free Text' }),
      'x',
    ]) {
      expect(eventOfAuditRow(bad)).toBeNull();
    }
    const { until: _until, revoked_by: _by, revoked_at: _at, ...bare } = grant();
    expect(isMergeGrant(bare)).toBe(true);
    expect(isMergeGrant(grant())).toBe(true);
    expect(isMergeGrant(grant({ base: 'main', release: true }))).toBe(true);
    // a release base in another case is a release base, as the hub compares it
    expect(isMergeGrant(grant({ base: 'Main', release: true }))).toBe(true);
    expect(isMergeGrant(grant({ base: 'Main', release: false }))).toBe(false);
    expect(isMergeGrant(grant({ release: true }))).toBe(false);
    expect(isMergeGrant(grant({ base: 'staging' }))).toBe(false);
    expect(isMergeGrant(grant({ revoked_by: PERSON }))).toBe(false);
    expect(isMergeFreeze({ frozen: true, set_by: PERSON, set_at: TIME })).toBe(true);
    expect(isMergeFreeze({ frozen: 'yes' })).toBe(false);
  });

  it('has words for every reason of ADR-1660 and "another reason" for any other code', () => {
    for (const code of [...REASONS, ...RULES]) expect(reasonKey(code)).toBe(`merge.reason.${code}`);
    expect(reasonKey('later_reason')).toBe('merge.reason.other');
    for (const catalog of [de, en])
      for (const code of [...REASONS, ...RULES]) expect(catalog, code).toHaveProperty([`reason.${code}`]);
  });
});

describe('the line of state', () => {
  const decision = (changes: Partial<Decision> = {}): Decision => ({
    verdict: 'wait',
    blockers: [],
    head_sha: HEAD,
    assessed_at: TIME,
    on_head: true,
    ...changes,
  });
  const target = (changes: Partial<MergeTarget> = {}): MergeTarget => ({
    org: ORG,
    wg: WG,
    repo: 'dfxswiss/agent',
    number: 42,
    base: 'develop',
    headSha: HEAD,
    state: 'open',
    draft: false,
    readAt: TIME,
    release: false,
    mergedAt: null,
    decision: decision(),
    ...changes,
  });
  const merge = (changes: Record<string, unknown> = {}) => request(changes) as MergeRequest;

  it('needs the approval of a person only for a release into main', () => {
    expect(['develop', 'staging', 'main', 'Main'].map((base) => needsApproval({ base }))).toEqual([
      false,
      false,
      true,
      true,
    ]);
  });

  it('says one state: of the pull request, of the merge of its head, or what the hub waits for', () => {
    expect(lineOf(target(), null)).toBe('waits');
    expect(lineOf(target({ state: 'merged' }), merge({ state: 'refused' }))).toBe('merged');
    expect(lineOf(target({ state: 'closed' }), null)).toBe('closed');
    for (const state of ['queued', 'running', 'merged', 'refused', 'failed', 'cancelled'] as const)
      expect(lineOf(target(), merge({ state }))).toBe(state);
    // an ended merge of an older head says nothing of this one, a live one still does
    expect(lineOf(target(), merge({ state: 'refused', head_sha: 'b'.repeat(40) }))).toBe('waits');
    expect(lineOf(target(), merge({ state: 'running', head_sha: 'b'.repeat(40) }))).toBe('running');
  });
});

describe('the tree of the merge conditions', () => {
  const PATH = `GET /v1/workgroups/${WG}/pulls/DFXswiss/agent/42/merge-conditions`;
  const tree = (points = metPoints()) => treeOf(treeAnswer(points), 'DFXswiss/agent', 42)!;

  it("reads the hub's answer as it is, from the hub alone", async () => {
    const client = new FakeClient();
    client.on(PATH, () => treeAnswer(pointsWith(mixedChecks())));
    const found = await loadConditions(context(client), WG, 'DFXswiss/agent', 42);
    expect(found).toMatchObject({ headSha: HEAD, judged: true, done: 9 });
    const point = found.points[6]!;
    expect(point).toMatchObject({ kind: 'checks', state: 'open' });
    expect(point.children[3]).toMatchObject({
      name: 'types',
      state: 'running',
      found: { code: 'check_running_usual', values: { minutes: '4', usual: '5' } },
      link: { kind: 'run', id: 103, run: null },
    });
    expect(onlyHub(client)).toBe(true);
    client.on(PATH, () => ({ ...treeAnswer(), number: 43 }));
    await expect(loadConditions(context(client), WG, 'DFXswiss/agent', 42)).rejects.toThrow();
  });

  it('refuses an answer of another pull request or out of form', () => {
    const [first, ...rest] = metPoints() as [RawEntry, ...RawEntry[]];
    const withFirst = (changes: Record<string, unknown>) => treeAnswer([{ ...first, ...changes } as RawEntry, ...rest]);
    const deep = group('a', [group('b', [group('c', [leaf('d', 'met', 'open')])])]);
    for (const bad of [
      null,
      treeAnswer(metPoints(), { repo: 'dfxswiss/api' }),
      treeAnswer(metPoints(), { repo: 7 }),
      treeAnswer(metPoints(), { head_sha: 'x' }),
      treeAnswer(metPoints(), { base: '' }),
      treeAnswer(metPoints(), { judged: 'yes' }),
      treeAnswer(metPoints(), { done: 11 }),
      treeAnswer(metPoints(), { done: -1 }),
      treeAnswer([]),
      treeAnswer([...metPoints(), leaf('text', 'met', 'text_ok')]),
      treeAnswer([deep]),
      treeAnswer(metPoints(), { points: ['x'] }),
      withFirst({ state: 'done' }),
      withFirst({ key: 'A key' }),
      withFirst({ kind: 'Kind' }),
      withFirst({ name: 7 }),
      withFirst({ found: null }),
      withFirst({ found: { code: 'Part', values: {} } }),
      withFirst({ found: { code: 'part', values: null } }),
      withFirst({ found: { code: 'part', values: { done: 1.5 } } }),
      withFirst({ read_at: 'soon' }),
      withFirst({ link: { kind: 'elsewhere' } }),
      withFirst({ link: { kind: 'run' } }),
      withFirst({ link: { kind: 'run', id: 0 } }),
      withFirst({ link: { kind: 'review' } }),
      withFirst({ link: { kind: 'review', run: 3 } }),
      withFirst({ children: 'x' }),
    ])
      expect(treeOf(bad, 'dfxswiss/agent', 42), JSON.stringify(bad)?.slice(0, 200)).toBeNull();
  });

  it('names the places of an address, and what changed between two answers', () => {
    expect(withParents('checks.checks_passed-2.check-1')).toEqual([
      'checks',
      'checks.checks_passed-2',
      'checks.checks_passed-2.check-1',
    ]);
    expect(withParents('')).toEqual([]);
    const before = statesOf(tree());
    const after = statesOf(tree(pointsWith(mixedChecks())));
    // a check only one of the answers has is no change
    expect([...changedPlaces(before, after)]).toEqual([
      'checks',
      'checks.all_checks',
      'checks.check-0000000001',
      'checks.check-0000000002',
      'checks.check-0000000003',
    ]);
    expect(changedPlaces(after, after).size).toBe(0);
  });

  it('has words in both languages for every entry and finding of the answers', () => {
    const texts: readonly Record<string, string>[] = [de, en];
    const walk = (entries: readonly RawEntry[]) => {
      for (const entry of entries) {
        for (const catalog of texts) {
          expect(catalog).toHaveProperty([`tree.kind.${entry.kind}`]);
          expect(catalog).toHaveProperty([`tree.found.${entry.found.code}`]);
          if (entry.children.length === 0) expect(catalog).toHaveProperty([`tree.asked.${entry.kind}`]);
        }
        walk(entry.children);
      }
    };
    walk(pointsWith(mixedChecks(), blockedReview()));
  });
});

describe('calls', () => {
  it('confirms the hub row and asks exactly that target with an idempotency key', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => row());
    client.on(`POST /v1/workgroups/${WG}/merge-requests`, () => request()); // the hub answers the request itself
    const target = await loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42);
    expect(target).toMatchObject({ base: 'develop', headSha: HEAD, state: 'open', release: false, readAt: TIME });
    expect(await requestMerge(context(client), target, 'replay-0001')).toEqual(request());
    expect(client.of(`POST /v1/workgroups/${WG}/merge-requests`)[0]!.body).toEqual({
      repo: 'dfxswiss/agent',
      number: 42,
      base: 'develop',
      head_sha: HEAD,
      idempotency_key: 'replay-0001',
    });
    // a new key for a new request
    await requestMerge(context(client), target);
    const key = (client.of(`POST /v1/workgroups/${WG}/merge-requests`)[1]!.body as { idempotency_key: string })
      .idempotency_key;
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
    await expect(requestMerge(context(client), target, 'short')).rejects.toThrow('request_invalid');
    expect(onlyHub(client)).toBe(true);
  });

  it('never takes an answer of another target as the request', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => row());
    const target = await loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42);
    for (const other of [request({ head_sha: 'b'.repeat(40) }), request({ base: 'main' }), request({ number: 7 })]) {
      client.on(`POST /v1/workgroups/${WG}/merge-requests`, () => other);
      await expect(requestMerge(context(client), target)).rejects.toThrow('unavailable');
    }
  });

  it('marks a release base and refuses a row out of form', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/7`, () => row({ number: 7, base: 'staging' }));
    expect((await loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 7)).release).toBe(true);
    for (const bad of [row({ head_sha: 'x' }), row({ repo: 'other/repo' }), row({ base: null }), row({ number: 1 })]) {
      client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => bad);
      await expect(loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42)).rejects.toThrow('unavailable');
    }
  });

  it('takes the stored decision of exactly the head, and the time of the merge', async () => {
    const client = new FakeClient();
    const path = `GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`;
    const decision = { verdict: 'wait', blockers: ['checks'], head_sha: HEAD, assessed_at: TIME, on_head: true };
    const read = (changes: Record<string, unknown>) => {
      client.on(path, () => row(changes));
      return loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42);
    };
    expect(await read({})).toMatchObject({ decision: null, mergedAt: null });
    expect((await read({ decision })).decision).toEqual(decision);
    expect((await read({ decision: { ...decision, on_head: false } })).decision).toBeNull();
    expect((await read({ decision: { ...decision, head_sha: 'b'.repeat(40) } })).decision).toBeNull();
    expect((await read({ state: 'merged', merged_at: TIME })).mergedAt).toBe(TIME);
    await expect(read({ decision: { verdict: 'yes' } })).rejects.toThrow('unavailable');
    await expect(read({ merged_at: 7 })).rejects.toThrow('unavailable');
  });

  it('lists, finds and cancels requests', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/workgroups/${WG}/merge-requests`, () => ({ requests: [request()], cut: false }));
    // the answer of ADR-1660 is the request itself
    client.on(`POST /v1/workgroups/${WG}/merge-requests/${ID}/cancel`, () => request({ state: 'cancelled' }));
    expect((await listRequests(context(client), WG)).requests).toHaveLength(1);
    expect(await findRequest(context(client), WG, ID)).toEqual(request());
    await expect(findRequest(context(client), WG, PERSON)).rejects.toThrow('not_found');
    expect((await cancelRequest(context(client), WG, ID)).state).toBe('cancelled');
    client.on(`GET /v1/workgroups/${WG}/merge-requests`, () => ({ requests: [request({ state: 'x' })], cut: false }));
    await expect(listRequests(context(client), WG)).rejects.toThrow('unavailable');
  });

  it('reads the decision history from the audit of the workgroup, oldest first', async () => {
    const client = new FakeClient();
    const rows = [
      auditRow(ID, { event: 'merged', state: 'merged', attempts: 1 }, { at: '2026-12-18T17:00:02.000Z' }),
      auditRow(PERSON, { event: 'claimed', state: 'running' }),
      auditRow(ID, {}, { actor_kind: 'user', actor_id: PERSON, at: '2026-12-18T17:00:01.000Z' }),
    ];
    client.on(`GET /v1/orgs/${ORG}/audit`, () => ({ rows }));
    const history = await loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME });
    expect(history.kind === 'events' && history.events.map((event) => event.state)).toEqual(['queued', 'merged']);
    const [call] = client.of(`GET /v1/orgs/${ORG}/audit`);
    expect(Object.fromEntries(new URLSearchParams(call!.target.split('?')[1]))).toEqual({
      action: 'pr.merge_request',
      wg: WG,
      target: ID,
      from: TIME,
      limit: '200',
    });
    expect(history.kind === 'events' && history.cut).toBe(false);
    for (const code of ['forbidden', 'not_found']) {
      client.on(`GET /v1/orgs/${ORG}/audit`, () => {
        throw new HubError(code, code === 'forbidden' ? 403 : 404);
      });
      expect(await loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME })).toEqual({
        kind: 'refused',
        code,
      });
    }
    client.on(`GET /v1/orgs/${ORG}/audit`, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME })).rejects.toThrow('unavailable');
    for (const bad of [{ rows: 'x' }, { rows: [auditRow(ID, { state: 'x' })] }]) {
      client.on(`GET /v1/orgs/${ORG}/audit`, () => bad);
      await expect(loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME })).rejects.toThrow('unavailable');
    }
    expect(onlyHub(client)).toBe(true);
  });

  it('follows the pages of the audit and says when the history is cut', async () => {
    const client = new FakeClient();
    const pages: Record<string, unknown> = {
      first: { rows: [auditRow(ID, { event: 'merged', state: 'merged' })], next_before: 'p2' },
      p2: { rows: [auditRow(PERSON)], next_before: 'p3' },
      p3: { rows: [auditRow(ID, {}, { at: '2026-12-18T16:59:00.000Z' })], next_before: null },
    };
    client.on(`GET /v1/orgs/${ORG}/audit`, (_body, target) => {
      const before = new URLSearchParams(target.split('?')[1]).get('before');
      return pages[before ?? 'first'];
    });
    const read = await loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME });
    expect(read.kind === 'events' && read.events.map((event) => event.state)).toEqual(['queued', 'merged']);
    expect(read.kind === 'events' && read.cut).toBe(false);
    client.on(`GET /v1/orgs/${ORG}/audit`, () => ({ rows: [], next_before: 'more' }));
    const cut = await loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME });
    expect(cut).toEqual({ kind: 'events', events: [], cut: true });
    expect(client.of(`GET /v1/orgs/${ORG}/audit`)).toHaveLength(3 + HISTORY_PAGES);
    client.on(`GET /v1/orgs/${ORG}/audit`, () => ({ rows: [], next_before: 7 }));
    await expect(loadHistory(context(client), ORG, WG, { id: ID, created_at: TIME })).rejects.toThrow('unavailable');
  });

  it('lists, sets and revokes grants and sets the freeze', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/workgroups/${WG}/merge-grants`, () => ({ grants: [grant()], cut: true }));
    client.on(`POST /v1/workgroups/${WG}/merge-grants`, () => grant({ base: 'main', release: true }));
    // a wrapped answer is read as well
    client.on(`POST /v1/workgroups/${WG}/merge-grants/${ID}/revoke`, () => ({
      grant: grant({ revoked_by: PERSON, revoked_at: TIME }),
    }));
    client.on(`GET /v1/orgs/${ORG}/merge-freeze`, () => ({ frozen: false, set_by: null, set_at: null }));
    client.on(`PUT /v1/orgs/${ORG}/merge-freeze`, (body) => ({ ...(body as object), set_by: PERSON, set_at: TIME }));
    // a hub without `can_manage` gives no right
    expect(await listGrants(context(client), WG)).toEqual({ grants: [grant()], cut: true, canManage: false });
    client.on(`GET /v1/workgroups/${WG}/merge-grants`, () => ({ grants: [], cut: false, can_manage: true }));
    expect((await listGrants(context(client), WG)).canManage).toBe(true);
    await setGrant(context(client), WG, { personId: PERSON, repo: 'DFXswiss/agent', base: 'main', until: null });
    expect(client.of(`POST /v1/workgroups/${WG}/merge-grants`)[0]!.body).toEqual({
      person_id: PERSON,
      repo: 'dfxswiss/agent',
      base: 'main',
      release: true,
    });
    expect((await revokeGrant(context(client), WG, ID)).revoked_at).toBe(TIME);
    expect((await loadFreeze(context(client), ORG)).frozen).toBe(false);
    expect((await setFreeze(context(client), ORG, true)).frozen).toBe(true);
    expect(client.of(`PUT /v1/orgs/${ORG}/merge-freeze`)[0]!.body).toEqual({ frozen: true });
    client.on(`GET /v1/orgs/${ORG}/merge-freeze`, () => ({ frozen: false, can_manage: false }));
    expect((await loadFreeze(context(client), ORG)).can_manage).toBe(false);
    for (const bad of [{ frozen: false, can_manage: 'no' }]) {
      client.on(`GET /v1/orgs/${ORG}/merge-freeze`, () => bad);
      await expect(loadFreeze(context(client), ORG)).rejects.toThrow('unavailable');
    }
    client.on(`GET /v1/workgroups/${WG}/merge-grants`, () => ({ grants: [], cut: false, can_manage: 1 }));
    await expect(listGrants(context(client), WG)).rejects.toThrow('unavailable');
    expect(onlyHub(client)).toBe(true);
  });

  it('lists, appoints and ends merge managers', async () => {
    const client = new FakeClient();
    const manager = (changes: Record<string, unknown> = {}) => ({
      id: ID,
      person_id: PERSON,
      set_by: PERSON,
      set_at: TIME,
      ...changes,
    });
    client.on(`GET /v1/orgs/${ORG}/merge-managers`, () => ({ managers: [manager()], cut: false, can_manage: true }));
    client.on(`POST /v1/orgs/${ORG}/merge-managers`, () => ({ manager: manager() }));
    client.on(`POST /v1/orgs/${ORG}/merge-managers/${ID}/end`, () => manager({ ended_by: PERSON, ended_at: TIME }));
    // the optional fields the hub leaves out read as null
    expect(await listManagers(context(client), ORG)).toEqual({
      managers: [{ ...manager(), ended_by: null, ended_at: null }],
      cut: false,
      canManage: true,
    });
    expect((await setManager(context(client), ORG, PERSON)).person_id).toBe(PERSON);
    expect(client.of(`POST /v1/orgs/${ORG}/merge-managers`)[0]!.body).toEqual({ person_id: PERSON });
    expect((await endManager(context(client), ORG, ID)).ended_at).toBe(TIME);
    expect(client.of(`POST /v1/orgs/${ORG}/merge-managers/${ID}/end`)[0]!.body).toEqual({});
    // another person or another manager than asked for is never taken
    await expect(setManager(context(client), ORG, ID)).rejects.toThrow('unavailable');
    client.on(`POST /v1/orgs/${ORG}/merge-managers/${PERSON}/end`, () => manager());
    await expect(endManager(context(client), ORG, PERSON)).rejects.toThrow('unavailable');
    for (const bad of [
      { managers: [manager({ ended_by: PERSON })], cut: false },
      { managers: [manager({ set_by: 'x' })], cut: false },
      { managers: [], cut: false, can_manage: 'x' },
      { managers: ['x'], cut: false },
      { managers: [] },
    ]) {
      client.on(`GET /v1/orgs/${ORG}/merge-managers`, () => bad);
      await expect(listManagers(context(client), ORG)).rejects.toThrow('unavailable');
    }
    expect(onlyHub(client)).toBe(true);
  });

  it('refuses every answer out of form', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => row());
    const target = await loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42);
    const bad = { id: 'x' };
    client.on(`POST /v1/workgroups/${WG}/merge-requests`, () => bad);
    client.on(`POST /v1/workgroups/${WG}/merge-requests/${ID}/cancel`, () => bad);
    client.on(`POST /v1/workgroups/${WG}/merge-grants`, () => bad);
    client.on(`POST /v1/workgroups/${WG}/merge-grants/${ID}/revoke`, () => bad);
    client.on(`GET /v1/orgs/${ORG}/merge-freeze`, () => bad);
    client.on(`PUT /v1/orgs/${ORG}/merge-freeze`, () => bad);
    const draft = { personId: PERSON, repo: 'DFXswiss/agent', base: 'develop', until: null };
    for (const call of [
      () => requestMerge(context(client), target),
      () => cancelRequest(context(client), WG, ID),
      () => setGrant(context(client), WG, draft),
      () => revokeGrant(context(client), WG, ID),
      () => loadFreeze(context(client), ORG),
      () => setFreeze(context(client), ORG, true),
    ]) {
      await expect(call()).rejects.toThrow('unavailable');
    }
    // a cancel or revoke answer of another request or grant is never taken
    client.on(`POST /v1/workgroups/${WG}/merge-requests/${ID}/cancel`, () => request({ id: PERSON }));
    await expect(cancelRequest(context(client), WG, ID)).rejects.toThrow('unavailable');
    client.on(`POST /v1/workgroups/${WG}/merge-grants/${ID}/revoke`, () => grant({ id: PERSON }));
    await expect(revokeGrant(context(client), WG, ID)).rejects.toThrow('unavailable');
    for (const answer of [
      { grants: [] },
      { grants: 'x', cut: false },
      { grants: [grant({ release: true })], cut: false },
    ]) {
      client.on(`GET /v1/workgroups/${WG}/merge-grants`, () => answer);
      await expect(listGrants(context(client), WG)).rejects.toThrow('unavailable');
    }
    for (const answer of [{ requests: [] }, { requests: 'x', cut: false }, { requests: ['x'], cut: false }]) {
      client.on(`GET /v1/workgroups/${WG}/merge-requests`, () => answer);
      await expect(listRequests(context(client), WG)).rejects.toThrow('unavailable');
    }
    client.on(`GET /v1/workgroups/${WG}/merge-grants`, () => ({ grants: ['x'], cut: false }));
    await expect(listGrants(context(client), WG)).rejects.toThrow('unavailable');
    // every state of the hub's row is read, a missing read time is null, and any other state is refused
    for (const state of ['merged', 'closed']) {
      client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => row({ state }));
      expect((await loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42)).state).toBe(state);
    }
    const { read_at: _read, ...unread } = row();
    client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => unread);
    expect((await loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42)).readAt).toBeNull();
    client.on(`GET /v1/orgs/${ORG}/pulls/DFXswiss/agent/42`, () => row({ state: 'draft' }));
    await expect(loadTarget(context(client), ORG, WG, 'DFXswiss/agent', 42)).rejects.toThrow('unavailable');
  });

  it('names the reason of a refusal', () => {
    expect(mergeErrorReason(new HubError('conflict', 409, { reason: 'stale_head' }))).toBe('stale_head');
    expect(mergeErrorReason(new HubError('forbidden', 403, { reason: 'no_grant' }))).toBe('no_grant');
    expect(mergeErrorReason(new HubError('forbidden', 403))).toBeNull();
    expect(mergeErrorReason(new HubError('unavailable', 503, { reason: 'x' }))).toBeNull();
    expect(mergeErrorReason(new HubError('conflict', 409, { reason: 'Free Text' }))).toBeNull();
    expect(mergeErrorReason(new Error('x'))).toBeNull();
  });
});

describe('live progress', () => {
  it('reads again only a live request on a visible page', () => {
    expect(nextReadIn({ state: 'queued' }, true)).toBe(FOLLOW_MS);
    expect(nextReadIn({ state: 'running' }, true)).toBe(FOLLOW_MS);
    expect(nextReadIn({ state: 'running' }, false)).toBeNull();
    for (const state of ['merged', 'refused', 'failed', 'cancelled'] as const)
      expect(nextReadIn({ state }, true)).toBeNull();
    expect(nextReadIn(null, true)).toBeNull();
  });

  it('follows the live request of the pull request, else its newest ended one', () => {
    const ended = request({ id: '0193002d-0000-7000-8000-000000000005', state: 'refused', updated_at: TIME });
    const newer = request({
      id: '0193002d-0000-7000-8000-000000000006',
      state: 'failed',
      updated_at: '2026-12-18T18:00:00.000Z',
    });
    const live = request({ id: '0193002d-0000-7000-8000-000000000007', state: 'running' });
    const other = request({ id: '0193002d-0000-7000-8000-000000000008', number: 7 });
    const all = [ended, newer, other] as MergeRequest[];
    expect(requestOf(all, 'DFXswiss/agent', 42)?.id).toBe(newer.id);
    expect(requestOf([...all, live] as MergeRequest[], 'DFXswiss/agent', 42)?.id).toBe(live.id);
    expect(requestOf(all, 'DFXswiss/agent', 99)).toBeNull();
  });
});
