// The hub of an organization's subscriptions of both providers as its active admin manages them (ADR-1892, ADR-1882 as
// amended on 2026-12-27), on top of `orgWorld`: every record lies in one place (`rows`) with its owner, so a move
// between the user and the organization is a change of that owner; the one list of either owner, the newest ID first
// (every row has the same time of its last change); and the transfer jobs of `/v1/orgs/{org}/subscription-transfers`
// (one pending item per record, `done` or `failed`). With `older` it is a hub before the one list (PR-3381): it refuses
// `list=one`, names the organization's records of the second provider in `program_records` with the primary one first,
// and serves the user's own one as `/v1/me/credentials/openai_subscription` alone, whose write knows neither
// `same_login`, `expected_sig` nor `logout`; what that one needs (`needs`) it names in the figures alone.
// Every write is checked for its addresses (`address-rule.ts`), and a record in `unlisted` is in no list yet.
import type { PlatformConfig } from '../../../src/core/config/check';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { formatTime } from '../../../src/core/encoding/time';
import { parseJson } from '../../../src/core/encoding/json';
import { openCredential } from '../../../src/core/crypto/credential';
import type { Secret } from '../../../src/core/crypto/secret';
import type { Sealed } from '../../../src/core/crypto/signed';
import { HubError } from '../../../src/core/net/signedFetch';
import { AUTH_CLAIM, PROFILE_CLAIM, PROGRAM_KIND } from '../../../src/core/subscriptions/addresses';
import { setConfig } from '../../../src/core/store/slices/config';
import { sealed } from '../github/identity-hub';
import type { Actor } from '../log/world';
import { TS } from '../log/world';
import { account, SUMMARY, unchecked, variant } from '../subscriptions/answer';
import { type AddressedWrite, checkAddresses } from './address-rule';
import { firstOf } from './first-rows';
import { orgWorld, refuseOneList } from './org-hub';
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

/** An access token of the second program that names its address and its account in its claims, as one pasted by hand;
 *  its signature is not read. */
export const pastedToken = (email: string, account: unknown): string => {
  const claims = { [PROFILE_CLAIM]: { email }, [AUTH_CLAIM]: { chatgpt_account_id: account } };
  return `x.${btoa(JSON.stringify(claims)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')}.x`;
};

interface Job {
  readonly id: string;
  readonly started_by: string;
  readonly direction: string;
  readonly filter: string;
  readonly items: Map<string, string>;
}

const headerOf = (row: Row) => (row.record as Sealed).header as Record<string, unknown>;
const isProgram = (row: Row) => headerOf(row).kind === 'openai_subscription';

export interface ManageOptions {
  readonly member?: boolean;
  readonly on?: boolean;
  readonly multiAgent?: boolean;
  /** A hub before the one list (module comment). */
  readonly older?: boolean;
}

export async function manageWorld(options: ManageOptions = {}) {
  const older = options.older === true;
  const { t, hub, key, answer } = await orgWorld(options);
  setConfig(t.store, {
    models: {},
    defaults: {},
    features: { org_subscriptions: options.on ?? true, multi_agent: options.multiAgent ?? true },
  } as unknown as PlatformConfig);
  hub.rows.clear();
  hub.older = older;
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
  /** Whether a device of the user runs an older runner, without `subscriptions.own_words`. */
  const devices = { older: false };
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
    // the organizations of its use hold its address, as every real writer leaves it
    const uses = (content as { use?: { orgs: string[] } }).use?.orgs ?? [];
    hub.rows.set(id, { primary: extra.primary === true, record, version, reading: extra.reading ?? null, owner, uses });
  };

  // a write keeps the owner and the place of the record, and names the stored version
  const handle = hub.handle.bind(hub);
  hub.handle = (method, id, sent) => {
    const known = hub.rows.get(id);
    // by its ID an older hub knows no own record of the second provider
    if (older && known !== undefined && ownerOf(known) === me && isProgram(known)) throw new HubError('not_found', 404);
    return byId(method, id, sent);
  };
  const byId: typeof hub.handle = (method, id, sent) => {
    const known = hub.rows.get(id);
    if (method === 'PUT' && ('expected_sig' in sent || 'compared' in sent)) {
      // a field an older hub does not know: it points at the body
      if (older) throw new HubError('request_invalid', 400, { pointers: [''] });
      if (known !== undefined && (known.record as Sealed).sig !== sent.expected_sig)
        throw new HubError('version_conflict', 409);
    }
    if (method === 'PUT' && 'compared' in sent) {
      if (hub.alone) throw new HubError('request_invalid', 400, { pointers: [''] });
      hub.checkCompared(sent.compared as Parameters<typeof hub.checkCompared>[0]);
    }
    if (method === 'PUT' && hub.failPut.length === 0 && (known?.version ?? 0) !== sent.expected_version)
      throw new HubError('version_conflict', 409);
    const found = handle(method, id, sent);
    // the owner's use ends the mark of a person's primary record
    if (method === 'PUT' && known !== undefined) {
      const primary = known.primary && (sent.use === undefined || ownerOf(known) !== me);
      hub.rows.set(id, { ...hub.rows.get(id)!, primary, owner: ownerOf(known) });
    }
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
  /** A row of the one list. */
  const oneRow = (id: string, row: Row) => ({
    ...meta(id, row),
    kind: isProgram(row) ? PROGRAM_KIND : 'claude_subscription',
    provider: isProgram(row) ? 'openai' : 'claude',
    use: {},
    state: null,
    fable_state: null,
    duplicate: null,
    limits: [],
  });
  const all = (owner: string) =>
    [...hub.rows.entries()].filter(([, row]) => ownerOf(row) === owner).sort(([a], [b]) => (a < b ? 1 : -1));
  const of = (owner: string, program: boolean) =>
    [...hub.rows.entries()].filter(([, row]) => ownerOf(row) === owner && isProgram(row) === program);
  /** The records of `owner` no list names yet. */
  const hidden = (owner: string) => all(owner).flatMap(([id]) => (unlisted.has(id) ? [id] : []));
  const listed = (rows: [string, Row][]) => rows.filter(([id]) => !unlisted.has(id));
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
  const sealedOf = (rows: readonly [string, Row][]) => rows.map(([id, row]) => ({ id, record: row.record }));
  t.client.on(`GET /v1/orgs/${t.org}/subscriptions`, (_body, target) => {
    const common = {
      ...answer,
      rotation_due: false,
      owner_requests: { count: 0, subscriptions: [] },
      addresses: entries(t.org, stored.org),
    };
    if (!older)
      return firstOf(
        {
          ...common,
          subscriptions: listed(all(t.org)).map(([id, row]) => oneRow(id, row)),
          kas: null,
          // also of the ones no list names yet
          records: sealedOf(all(t.org)),
          ...(target.includes('limit=') && { primary_held: of(t.org, true).some(([, row]) => row.primary) }),
        },
        target,
        'subscriptions_total',
        hidden(t.org),
      );
    refuseOneList(target);
    return {
      ...common,
      subscriptions: listed(of(t.org, false)).map(([id, row]) => meta(id, row)),
      records: sealedOf(of(t.org, false)),
      program_records: listed(of(t.org, true))
        .sort(([, one], [, other]) => Number(other.primary) - Number(one.primary))
        .map(([id, row]) => ({ ...meta(id, row), kind: PROGRAM_KIND, record: row.record })),
    };
  });
  t.client.on('GET /v1/me/subscriptions', (_body, target) => {
    const own_addresses = entries(me, stored.own);
    if (!older)
      return firstOf(
        { subscriptions: listed(all(me)).map(([id, row]) => oneRow(id, row)), own_addresses },
        target,
        'total',
        hidden(me),
      );
    refuseOneList(target);
    return { subscriptions: listed(of(me, false)).map(([id, row]) => meta(id, row)), own_addresses };
  });
  if (older)
    t.client.on(SUMMARY, (_body, target) => {
      refuseOneList(target);
      const rows = [
        ...listed(of(me, false)).map(([id]) => account(id)),
        ...listed(of(me, true)).map(([id]) =>
          account(id, { source: 'program', provider: 'openai', program: { need: needs.get(id) ?? null } }),
        ),
      ];
      // an older hub's form, which `answer` does not check
      return unchecked(t.clock.now, variant(t.clock.now, rows));
    });
  // the own login of either provider by its kind, which serves an older client and an older hub too
  const primaryOwn = (kind: string) => {
    const found = of(me, kind === PROGRAM_KIND).find(([, row]) => row.primary);
    if (found === undefined) throw new HubError('not_found', 404);
    return found;
  };
  if (older)
    t.client.on('GET /v1/me/credentials', () => ({
      credentials: of(me, true)
        .filter(([, row]) => row.primary)
        // stored when it was signed
        .map(([, { version, record }]) => {
          const { ts } = (record as { header: { ts: string } }).header;
          return { kind: PROGRAM_KIND, version, epoch: 1, updated_at: ts };
        }),
    }));
  for (const kind of ['claude_subscription', PROGRAM_KIND]) {
    const byKind = `/v1/me/credentials/${kind}`;
    t.client.on(`GET ${byKind}`, () => ({ record: primaryOwn(kind)[1].record }));
    t.client.on(`PUT ${byKind}`, (sent) => {
      // a field an older hub does not know: it points at the body
      if (older && ['same_login', 'logout'].some((field) => field in (sent as object)))
        throw new HubError('request_invalid', 400, { pointers: [''] });
      // a new login names its account; the owner's words alone change nothing of it, and a hub from before asks for none
      const { same_login: words } = sent as { same_login?: boolean };
      checkAddresses(sent as AddressedWrite, !older && words !== true, []);
      return byId('PUT', primaryOwn(kind)[0], sent as Record<string, unknown>);
    });
    t.client.on(`DELETE ${byKind}`, () => byId('DELETE', primaryOwn(kind)[0], {}));
  }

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
    // a hub from before 2026-12-29 moves no primary record of the first provider
    const wanted = subscriptions.map((item) => hub.rows.get(item));
    if (older && wanted.some((row) => row?.primary === true && !isProgram(row)))
      throw new HubError('request_invalid', 400, { pointers: ['/subscriptions'] });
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
    const { expected_sig: sig } = sent.body as { expected_sig?: string };
    const { own_words: words } = sent.body as { own_words?: boolean };
    if (older && (sig ?? words) !== undefined) throw new HubError('request_invalid', 400, { pointers: [''] });
    checkAddresses(sent.body as AddressedWrite, true, job.direction === 'to_org' ? [t.org] : []);
    const row = hub.rows.get(subscription!)!;
    if (row.version !== expected || (sig !== undefined && (row.record as Sealed).sig !== sig))
      throw new HubError('version_conflict', 409);
    const header = record.header as Record<string, unknown>;
    const target_ = job.direction === 'to_org' ? t.org : me;
    if (header.owner !== target_ || header.id !== subscription || header.version !== expected + 1)
      throw new HubError('request_invalid', 400, { pointers: ['/record'] });
    const program = isProgram(row);
    // back at a person a record is a further one unless the item says that its use names nobody
    const { use } = sent.body as { use?: { pool: boolean; orgs: string[] } };
    const chosen = target_ === me && !(use?.pool === false && use.orgs.length === 0);
    // an older runner misreads a primary record of the first provider with words of its owner; without `own_words` the
    // hub counts the device for both
    const misread = target_ === me && devices.older && words !== false && (!program || words === undefined);
    const held = of(target_, program).some(([, item]) => item.primary);
    hub.rows.set(subscription!, {
      // an organization holds a primary record of the second provider alone (`ORG_PRIMARY_KINDS`)
      primary: !chosen && !misread && !held && (program || target_ === me),
      record,
      version: expected + 1,
      reading: null,
      owner: target_,
    });
    job.items.set(subscription!, 'done');
    const without = target_ === me && !held && (chosen || misread);
    return { state: 'done', version: expected + 1, ...(without && { own_sessions: false }) };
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
  return { t, hub, key, needs, failures, unlisted, stored, jobs, fail, before, devices, put, opened, owner, at };
}

export type ManageWorld = Awaited<ReturnType<typeof manageWorld>>;

/** The organization's subscription of the first provider and three of the second one: the primary one without a name, a
 *  named further one that waits for a login, and one of the same account as the primary one; and the user's own of both
 *  providers. */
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
  // the hub prefers no device that cannot serve the purpose it is asked for
  const serves = (target: string) => {
    const purpose = new URLSearchParams(target.split('?')[1]).get('purpose');
    return purpose === null ? can.length > 0 : can.includes(purpose);
  };
  t.client.on('GET /v1/me/devices', (_body, target) => ({
    devices: [
      {
        device_id: t.device.id,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online: true,
        last_seen_at: null,
        can,
        features: w.devices.older ? [] : ['subscriptions.own_words'],
      },
    ],
    preferred: serves(target) ? t.device.id : null,
  }));
}
