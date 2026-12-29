// The routes of a person's own acts on GitHub (ADR-3726) on the scriptable client of the task world: the page of one pull
// request, the order of an act with its sealed request, the runs of the branch, and a central executor of the verified log
// that takes the request (`core/requests/devices-hub.ts`) and answers the proof of the person's account (`withProof`).
// Nothing is verified here: the hub's own tests do that.
import { newHeader, sealCredential } from '../../../src/core/crypto/credential';
import { sealResponse } from '../../../src/core/crypto/request';
import { bodyJson } from '../../../src/core/encoding/json';
import { setLog } from '../../../src/core/store/slices/orgs';
import { actor } from '../log/world';
import type { TaskWorld } from '../tasks/world';

export const PULL = { repo: 'DFXswiss/agent', number: 2274 };
export const HEAD = '2'.repeat(40);
export const NODE = 'PR_kwDOexample2274';
export const AT = '2026-12-28T10:00:00.000Z';
export const ACT_ID = '0193002d-0000-7000-8000-0000000000e1';

export const right = (change: Record<string, unknown> = {}) => ({
  account_id: 42,
  role: 'admin',
  read_at: AT,
  reason: null,
  ...change,
});

/** One act as the hub keeps it. */
export const actRow = (person: string, change: Record<string, unknown> = {}) => ({
  id: ACT_ID,
  act: 'merge',
  person_id: person,
  head_sha: HEAD,
  passed_over: [] as string[],
  role: 'admin',
  created_at: AT,
  state: 'waiting',
  outcome: null as string | null,
  outcome_at: null as string | null,
  ...change,
});

/** The hub's answer for an open pull request into `develop` whose merge passes over two conditions. */
export const actsPage = (change: Record<string, unknown> = {}) => ({
  repo: PULL.repo.toLowerCase(),
  number: PULL.number,
  state: 'open',
  draft: false,
  base: 'develop',
  head: 'feature',
  head_sha: HEAD,
  node_id: NODE as string | null,
  right: right(),
  acts: [
    { act: 'merge', refusal: null, conditions: ['checks_running', 'failed: platform / unit'] },
    { act: 'ready', refusal: 'not_draft', conditions: [] },
    { act: 'approve', refusal: null, conditions: [] },
    { act: 'close', refusal: null, conditions: [] },
    { act: 'reopen', refusal: 'not_closed', conditions: [] },
  ],
  release_wg: null as string | null,
  newest: [] as unknown[],
  outside: null as unknown,
  ...change,
});

/** `page` as the hub answers it to a read of `target`: with `conditions` of what each act passed over the first ones and
 *  the number of all, without it the whole lists and no number. */
export function shortActs(page: ReturnType<typeof actsPage>, target: string) {
  const conditions = new URLSearchParams(target.split('?')[1]).get('conditions');
  if (conditions === null) return page;
  const newest = (page.newest as ReturnType<typeof actRow>[]).map((row) => ({
    ...row,
    passed_over: row.passed_over.slice(0, Number(conditions)),
    passed_over_total: row.passed_over.length,
  }));
  return { ...page, newest };
}

/** The read of a pull request whose repository the hub does not keep. */
export const outside = (change: Record<string, unknown> = {}) => ({
  outcome: 'read',
  waiting: false,
  asked_at: AT,
  read_at: AT,
  methods: ['merge', 'squash'] as string[] | null,
  method: 'squash' as string | null,
  ruled: [] as string[],
  ...change,
});

/** The hub's answer for such a pull request nobody read yet: no fact is known. */
export const unreadPage = (change: Record<string, unknown> = {}) =>
  actsPage({
    state: null,
    draft: null,
    base: null,
    head: null,
    head_sha: null,
    node_id: null,
    acts: [],
    outside: outside({ outcome: null, waiting: true, read_at: null, methods: null, method: null, ...change }),
  });

/** The act of an agent's request as the confirmation names it (`person_act_asked`). */
export const askedAct = (change: Record<string, unknown> = {}) => ({
  act: 'merge',
  repo: 'dfxswiss/example',
  number: 41,
  base: 'develop',
  head_sha: HEAD,
  method: 'squash',
  run_id: null,
  workflow: null,
  branch: null,
  node_id: NODE as string | null,
  account_id: 42,
  failed_only: false,
  passed_over: ['draft'],
  ...change,
});

export const run = (change: Record<string, unknown> = {}) => ({
  id: 77,
  attempt: 1,
  workflow: 'ci.yml',
  head_sha: HEAD,
  status: 'completed',
  conclusion: 'failure',
  created_at: AT,
  ...change,
});

export const actsRoute = (t: TaskWorld) => `/v1/orgs/${t.org}/person-acts`;
export const pullsRoute = (t: TaskWorld) => `POST /v1/orgs/${t.org}/person-pulls`;
export const runsRoute = (t: TaskWorld) => `GET /v1/orgs/${t.org}/workflow-runs`;

/** A central executor of the verified log that takes the acts of a person; `online` false: it is there and gone. */
export async function withExecutor(t: TaskWorld, { online = true, features = ['github.person_act'] } = {}) {
  const device = await actor('dev-central');
  await t.world.admitDevice(t.me, device, [t.wg]);
  setLog(t.store, t.org, t.world.log!);
  const row = {
    device_id: device.id,
    kind: 'platform',
    org_id: t.org,
    wg_ids: [t.wg],
    online,
    last_seen_at: null,
    features,
  };
  t.client.on('GET /v1/me/devices', () => ({ devices: [row], central: [device.id] }));
  return { device, row };
}

/** Connects the GitHub account 42 of the person with a record they sealed themselves; the hub takes its number. With
 *  `source` "operator" it is the platform's account an operator installed for them. */
export async function connectAccount(t: TaskWorld, source = 'device_flow') {
  t.client.on('GET /v1/wraps', () => ({ wraps: [t.credWrap] }));
  const header = newHeader({
    id: '0190f000-0000-7000-8000-0000000000c1',
    owner: t.me.id,
    kind: 'github',
    version: 2,
    epoch: 1,
    author: t.me.id,
    ts: '2026-11-21T12:00:00.000Z',
  });
  const body = { token: 'gho_not_real', login: 'octo-cat', user_id: 42, scopes: [], created_at: header.ts, source };
  const record = await sealCredential(t.credKey, header, bodyJson(body), t.me.identity.sig.privateKey);
  t.client.on('GET /v1/me/credentials/github', () => ({ record }));
  t.client.on('PUT /v1/me/github-account', () => ({}));
}

/** The central executor asks GitHub whose account the record holds (`credential.check`, ADR-3819) and answers `valid` with
 *  the request; null: it never answers. The kinds of the requests it took. */
export function withProof(t: TaskWorld, device: Awaited<ReturnType<typeof actor>>, valid: boolean | null): string[] {
  const taken: string[] = [];
  t.client.on('POST /v1/device-requests', (posted) => {
    const { id, kind } = (posted as { envelope: { header: { id: string; kind: string } } }).envelope.header;
    taken.push(kind);
    t.client.on(`GET /v1/device-requests/${id}`, async () => {
      const header = {
        v: 1,
        id: '0193002d-0000-7000-8000-0000000000a1',
        user: t.me.id,
        device: device.id,
        kind,
        in_reply_to: id,
        seq: 1,
        final: true,
        ts: '2026-11-21T12:00:01.000Z',
        enc_alg: 'HPKE-X25519-A256GCM',
      };
      const body = bodyJson({ step: 'done', valid });
      const seal = () => sealResponse(header, t.me.identity.kemPublic(), body, device.identity.sig.privateKey);
      return {
        request_id: id,
        kind,
        device_id: device.id,
        state: valid === null ? 'delivered' : 'answered',
        created_at: '2026-11-21T12:00:00.000Z',
        expires_at: '2026-11-21T12:15:00.000Z',
        responses: valid === null ? [] : [{ seq: 1, envelope: await seal(), created_at: header.ts }],
      };
    });
    return { request_id: id, state: 'pending' };
  });
  return taken;
}
