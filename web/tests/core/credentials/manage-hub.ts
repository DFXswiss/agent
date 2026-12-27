// The hub of an organization's subscriptions of both agent programs as its active admin manages them (ADR-1892, ADR-1882
// as amended on 2026-12-25), on top of `orgWorld`: every record lies in one place (`rows`) with its owner, so a move
// between the user and the organization is a change of that owner; `program_records` with the primary one first; the
// transfer jobs of `/v1/orgs/{org}/subscription-transfers` (one pending item per record, `done` or `failed`); and the
// own login of the second program as `/v1/me/credentials/openai_subscription`. The summary names the user's own records
// of both programs, without the ones no list names yet (`unlisted`).
import type { PlatformConfig } from '../../../src/core/config/check';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { formatTime } from '../../../src/core/encoding/time';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import type { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { HubError } from '../../../src/core/net/signedFetch';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealed } from '../github/identity-hub';
import type { Actor } from '../log/world';
import { TS } from '../log/world';
import { account, answer as summaryAnswer, SUMMARY, variant } from '../subscriptions/answer';
import { type AddressedWrite, checkAddresses } from './address-rule';
import { orgWorld } from './org-hub';
import { body, type Row } from './sub-hub';

/** The organization's primary subscription of the second program and two further ones, and the user's own login. */
export const P1 = '0190f000-0000-7000-8000-0000000000f1';
export const P2 = '0190f000-0000-7000-8000-0000000000f2';
export const P3 = '0190f000-0000-7000-8000-0000000000f3';
export const MINE = '0190f000-0000-7000-8000-0000000000f9';
/** An own further subscription of the first program. */
export const SEAT = '0190f000-0000-7000-8000-0000000000fa';
export const PROGRAM_TOKEN = 'double-program-token-not-real';

/** The body of a login of the second program, addressed by the record's own `email`. */
export const programBody = (extra: Record<string, unknown> = {}) => ({
  token: PROGRAM_TOKEN,
  refresh_token: 'double-program-refresh-not-real',
  kind: 'oauth_login',
  ...extra,
});

interface Job {
  readonly id: string;
  readonly started_by: string;
  readonly direction: string;
  readonly filter: string;
  readonly items: Map<string, string>;
}

const headerOf = (row: Row) => (row.record as Sealed).header as Record<string, unknown>;
const isProgram = (row: Row) => headerOf(row).kind === 'openai_subscription';

export async function manageWorld(options: { member?: boolean; on?: boolean; multiAgent?: boolean } = {}) {
  const { t, hub, key, answer } = await orgWorld(options);
  setConfig(t.store, {
    models: {},
    defaults: {},
    features: { org_subscriptions: options.on ?? true, multi_agent: options.multiAgent ?? true },
  } as unknown as PlatformConfig);
  hub.rows.clear();
  const me = t.me.id;
  const needs = new Map<string, unknown>();
  /** The failures of the newest measurements by record ID, without a reading or beside one (none: an older hub). */
  const failures = new Map<string, unknown>();
  /** The records no list names yet: their first measurement has no outcome (ADR-1892 section 6d). */
  const unlisted = new Set<string>();
  /** The entries of the owners' lists (`addresses` of the organization, `own_addresses` of the user); a record without
   *  one here is listed with an address the hub holds that does not open in the browser (`entries`). */
  const stored: { org: unknown[]; own: unknown[] } = { org: [], own: [] };
  const jobs = new Map<string, Job>();
  /** What fails next: the start of a job, the write of its item. */
  const fail: { start: HubError[]; item: HubError[] } = { start: [], item: [] };
  /** Runs once before the next item is stored (another writer meanwhile). */
  const before: { item: (() => Promise<void>) | null } = { item: null };
  const ownerOf = (row: Row) => row.owner ?? me;

  /** Stores a record of `owner` as a device or an admin would have. */
  const put = async (
    id: string,
    content: unknown,
    extra: {
      program?: boolean;
      own?: boolean;
      primary?: boolean;
      key?: Secret;
      author?: Actor;
      reading?: unknown;
      /** When its writer signed it (`at`), the world's time without one. */
      ts?: string;
    } = {},
  ) => {
    const owner = extra.own === true ? me : t.org;
    const version = (hub.rows.get(id)?.version ?? 0) + 1;
    const record = await sealed(t, {
      id,
      owner,
      kind: extra.program === true ? 'openai_subscription' : 'claude_subscription',
      version,
      key: extra.key ?? (extra.own === true ? t.credKey : key),
      body: content,
      ...(extra.author !== undefined && { author: extra.author }),
      ...(extra.ts !== undefined && { ts: extra.ts }),
    });
    hub.rows.set(id, { primary: extra.primary === true, record, version, reading: extra.reading ?? null, owner });
  };

  // a write keeps the owner and the place of the record, and names the stored version
  const handle = hub.handle.bind(hub);
  hub.handle = (method, id, sent) => {
    const known = hub.rows.get(id);
    if (method === 'PUT' && known !== undefined && hub.failPut.length === 0 && known.version !== sent.expected_version)
      throw new HubError('version_conflict', 409);
    const found = handle(method, id, sent);
    if (method === 'PUT' && known !== undefined)
      hub.rows.set(id, { ...hub.rows.get(id)!, primary: known.primary, owner: ownerOf(known) });
    return found;
  };

  const meta = (id: string, row: Row) => ({
    id,
    owner_id: ownerOf(row),
    primary: row.primary,
    version: row.version,
    epoch: 1,
    created_at: TS,
    updated_at: TS,
    reading: row.reading,
    need: needs.get(id) ?? null,
    failure: failures.get(id) ?? null,
  });
  const of = (owner: string, program: boolean) =>
    [...hub.rows.entries()].filter(([, row]) => ownerOf(row) === owner && isProgram(row) === program);
  const listed = (owner: string, program: boolean) => of(owner, program).filter(([id]) => !unlisted.has(id));
  const entries = (owner: string, known: unknown[]) => [
    ...known,
    ...[...hub.rows.entries()]
      .filter(([id, row]) => ownerOf(row) === owner && !known.some((item) => (item as { id?: unknown }).id === id))
      .map(([id, row]) => ({
        id,
        kind: headerOf(row).kind,
        version: row.version,
        sealed: [],
        due: [],
        address: { epoch: 9, sealed: 'sealed-under-another-key' },
        owner_due: false,
      })),
  ];
  t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, () => ({
    ...answer,
    rotation_due: false,
    owner_requests: { count: 0, subscriptions: [] },
    addresses: entries(t.org, stored.org),
    subscriptions: listed(t.org, false).map(([id, row]) => meta(id, row)),
    records: of(t.org, false).map(([id, row]) => ({ id, record: row.record })),
    program_records: listed(t.org, true)
      .sort(([, one], [, other]) => Number(other.primary) - Number(one.primary))
      .map(([id, row]) => ({ ...meta(id, row), kind: 'openai_subscription', record: row.record })),
  }));
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: listed(me, false).map(([id, row]) => meta(id, row)),
    own_addresses: entries(me, stored.own),
  }));
  t.client.on(SUMMARY, () => {
    const now = Date.parse(TS);
    const records = listed(me, false).map(([id]) => account(id));
    const programs = listed(me, true).map(([id]) =>
      account(id, { source: 'program', provider: 'openai', program: { need: needs.get(id) ?? null } }),
    );
    return summaryAnswer(now, variant(now, [...records, ...programs]));
  });
  t.client.on('GET /v1/me/credentials/openai_subscription', () => {
    const found = of(me, true)[0];
    if (found === undefined) throw new HubError('not_found', 404);
    return { record: found[1].record };
  });

  // the transfer jobs (`agent_hub.subscriptions.orgowned`)
  const base = `/v1/orgs/${t.org}/subscription-transfers`;
  t.client.on(`POST ${base}`, (sent) => {
    const failure = fail.start.shift();
    if (failure !== undefined) throw failure;
    const { id, direction, filter, subscriptions } = sent as {
      id: string;
      direction: string;
      filter: string;
      subscriptions: string[];
    };
    for (const job of jobs.values())
      if (subscriptions.some((item) => job.items.get(item) === 'pending'))
        throw new HubError('conflict', 409, { reason: 'duplicate', transfer_id: job.id });
    jobs.set(id, {
      id,
      started_by: me,
      direction,
      filter,
      items: new Map(subscriptions.map((item) => [item, 'pending'])),
    });
    return { transfer: { id }, items: [] };
  });
  const fallback = t.client.request.bind(t.client);
  t.client.request = async (method: string, target: string, sent: { body?: unknown } = {}) => {
    if (!target.startsWith(`${base}/`)) return fallback(method, target, sent);
    t.client.calls.push({ method, target, body: sent.body });
    const [id, , subscription] = target.slice(base.length + 1).split('/') as [string, string?, string?];
    const job = jobs.get(id);
    if (job === undefined) throw new HubError('not_found', 404);
    if (method === 'GET')
      return {
        transfer: { id, started_by: job.started_by, direction: job.direction, filter: job.filter },
        items: [...job.items.entries()].map(([item, state]) => ({ subscription_id: item, state })),
      };
    const wait = before.item;
    before.item = null;
    if (wait !== null) await wait();
    const failure = fail.item.shift();
    if (failure !== undefined) throw failure;
    const { record, expected_version: expected } = sent.body as { record: Sealed; expected_version: number };
    checkAddresses(sent.body as AddressedWrite, true, job.direction === 'to_org' ? [t.org] : []);
    const row = hub.rows.get(subscription!)!;
    if (row.version !== expected) throw new HubError('version_conflict', 409);
    const header = record.header as Record<string, unknown>;
    const target_ = job.direction === 'to_org' ? t.org : me;
    if (header.owner !== target_ || header.id !== subscription || header.version !== expected + 1)
      throw new HubError('request_invalid', 400, { pointers: ['/record'] });
    const program = isProgram(row);
    hub.rows.set(subscription!, {
      primary: program && of(target_, true).every(([, item]) => !item.primary),
      record,
      version: expected + 1,
      reading: null,
      owner: target_,
    });
    job.items.set(subscription!, 'done');
    return { state: 'done', version: expected + 1 };
  };

  /** The body of a stored record, opened by the key of its present owner. */
  const opened = async (id: string) => {
    const row = hub.rows.get(id)!;
    const secret = ownerOf(row) === t.org ? key : t.credKey;
    const sig = b64uDecode(t.me.identity.public().sig);
    return parseJson(await openCredential(secret, row.record, sig)) as Record<string, unknown>;
  };
  const owner = (id: string) => (ownerOf(hub.rows.get(id)!) === t.org ? 'org' : 'me');
  /** A header time `ms` from the world's now. */
  const at = (ms: number) => formatTime(t.clock.now + ms);
  return { t, hub, key, needs, failures, unlisted, stored, jobs, fail, before, put, opened, owner, at };
}

export type ManageWorld = Awaited<ReturnType<typeof manageWorld>>;

/** Two subscriptions of the first program and three of the second one: the primary one without a name, a named further
 *  one that waits for a login, and one of the same account as the primary one; and the user's own of both programs. */
export async function fill(w: ManageWorld): Promise<void> {
  await w.put(SEAT, body({ name: 'My seat', email: 'seat@example.com', note: 'the review seat' }), { own: true });
  await w.put(MINE, programBody({ email: 'mine@example.com' }), { program: true, own: true, primary: true });
  await w.put('0190f000-0000-7000-8000-0000000000c1', body({ name: 'Tessa', email: 'tessa@example.com' }));
  await w.put(P2, programBody({ name: 'Second', note: 'for reviews', email: 'second@example.com' }), { program: true });
  await w.put(P1, programBody({ email: 'first@example.com' }), { program: true, primary: true });
  await w.put(P3, programBody({ email: 'First@example.com' }), { program: true });
  w.needs.set(P2, { cause: 'token_refused', blocker: 'manual', since: TS });
}

/** `GET /v1/me/devices` for a login of the organization's subscription of either program; `can` of the one device. */
export function manageDevices(w: ManageWorld, can: readonly string[] = ['subscription_login', 'program_login']) {
  const { t } = w;
  t.client.on('GET /v1/me/devices', () => ({
    devices: [
      {
        device_id: t.device.id,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online: true,
        last_seen_at: null,
        can,
      },
    ],
    preferred: can.length > 0 ? t.device.id : null,
  }));
}
