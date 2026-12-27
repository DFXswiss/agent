// The agent vault of the web client (ADR-101 decisions 1, 4 and 5; ADR-904 decisions 2, 3, 9 and 13, stage S1e;
// 03-api.md section 4.8). Twin of the agent tool's `agent-platform vault` (`agent_platform.vault`): the same records,
// checks and hub routes, so an item one of them writes opens in the other. Everything confidential is sealed and opened
// here; only the metadata of an item (`VaultEntry`: name, purpose, tags, kind, version, expiry, revocation, policy, VM
// release) leaves this module. A value leaves it only through `revealField`, for one field of an item of the user's own
// personal collection, on the user's explicit request; the caller shows it and forgets it (nothing is stored).
//
// - Collections (`collections`): the personal one (`cred`, sealed under the user's newest `CK`), every workgroup the
//   user reads (`wg`, its `WK`) and every organization the user is a member of (`org`, its `OK`), from the verified
//   logs; a collection is writable for the user (the personal one), a writer of the workgroup or an admin of the
//   organization - the hub's rule (`agent_hub.vault.store.require`), which decides.
// - Opening (`openItem`): the header names the item, its collection and its kind as the hub's metadata do; the author
//   is a writer of the collection - for a personal item the user or an active, not revoked agent of the user, never a
//   device (04-crypto.md section 4.4a); for a workgroup's a writer of it and for an organization's an admin, in a state
//   of the verified log in which the collection's epoch was the record's epoch (`writerKey`); the signature; the scope
//   key of the record's epoch; a body of `contracts/vault/<kind>.json` (`validBody`). An item that does not open is
//   `unverifiable` with its code. A personal item a former agent of the user wrote (`author_not_writer`) is never
//   re-signed by the browser: the agent tool repairs it under its narrow rule (`agent-platform credentials rotate`,
//   `agent_platform.resign`, ADR-082 section 9.14).
// - Writes: `addItem` (a new UUIDv7, version 1), `updateItem` (the rotation: the item opened, the given fields replaced
//   and the expiry kept or set, sealed again under the collection's newest key as version + 1; one retry after
//   `version_conflict`/`epoch_stale`), `revokeItem`, `setPolicy`, `setVmRelease` and `confirmSession` - the routes of
//   S1a-S1d. Every write is a request of the signed session the passkey opened (06-web.md section 2.6), like every
//   write of the web client.
// - `resealPersonalVault` (the part of `agent_platform.vault.reseal_personal` without its re-signing): after a rotation
//   of the user's `CK` (`credentials/rotation.ts`) and in the job `vault-reseal`, every personal item that is not
//   revoked, is sealed under an older epoch than the newest own `CK` and was written by the user or a current agent of
//   the user (the tool's `_own_key` rule) is sealed again by the user under the newest `CK` as version + 1 with the same
//   ID, kind, body and expiry. An item of another author is left for the agent tool and named in the result (`left`).
import { meOrgs } from '../account/session';
import { b64uDecode } from '../encoding/b64u';
import { isUuid7, uuid7 } from '../encoding/ids';
import { bodyJson, parseJson } from '../encoding/json';
import { formatTime, parseTime } from '../encoding/time';
import type { Fields } from '../crypto/fields';
import type { Identity } from '../crypto/keys';
import type { Secret } from '../crypto/secret';
import type { Sealed } from '../crypto/signed';
import { KINDS, newHeader, openItem as openRecord, SCOPES, sealItem, verifyItem } from '../crypto/vault';
import { listOwnKeys, type OwnKey, sealingKey } from '../credentials/records';
import { selfWrapperKey } from '../github/wrapper-keys';
import { epochKey, ORG, WG, WRITE } from '../log/state';
import type { VerifiedLog } from '../log/verify';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, requestErrorCode, type RequestsContext } from '../requests/client';
import { orgEntry } from '../store/slices/orgs';
import type { Store, StoreState } from '../store/store';

export type VaultScope = (typeof SCOPES)[number];
export type VaultKind = (typeof KINDS)[number];
export const CRED: VaultScope = 'cred';
export const VAULT_KINDS: readonly VaultKind[] = KINDS;
/** The kinds the add and change form offers: every kind but the owner's Telegram account, whose signed-in session
 *  only the agent tool's sign-in creates (`agent-platform vault telegram`, ADR-904 stage S2b; ADR-101 "Stage 2 note");
 *  the view lists and revokes such an item like every other. */
export const FORM_KINDS: readonly VaultKind[] = KINDS.filter((kind) => kind !== 'telegram_account');

/** The tools of a policy (ADR-101 decision 2; `agent_hub.vault.store.TOOLS`). */
export const TOOLS = [
  'browser',
  'mail',
  'web_request',
  'ssh',
  'totp',
  'test_env',
  'work_env',
  'vm_file',
  'telegram',
] as const;
export type VaultTool = (typeof TOOLS)[number];
/** The tools that reach a work or test VM only under a release of the item for one task (ADR-904 decision 3). */
export const VM_TOOLS: readonly VaultTool[] = ['test_env', 'work_env', 'vm_file', 'ssh'];
/** The kinds a VM tool that places a value may place, and the kind SSH forwarding takes (`store.VM_KINDS`,
 *  `store.SSH_KINDS`): the release is offered only for these. */
export const VM_KINDS: readonly VaultKind[] = ['api_key', 'login', 'secure_note', 'ssh_key'];
export const MAX_VM_MINUTES = 480;
export const MAX_POLICY_WGS = 50;
export const MAX_POLICY_TASKS = 100;
/** Items per page of `GET /v1/vault/items` (its largest `limit`, ADR-086 section 2). */
export const PAGE = 200;
const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);

function refuse(code: string): never {
  throw new RequestError(code);
}

// --- bodies (contracts/vault/<kind>.json) ---

/** The required and the optional fields of each kind (`agent_platform.vault.FIELDS`). */
export const FIELDS: Readonly<
  Record<VaultKind, { readonly required: readonly string[]; readonly optional: readonly string[] }>
> = {
  login: { required: ['password'], optional: ['username', 'url'] },
  api_key: { required: ['key'], optional: ['header', 'url', 'query', 'prefix'] },
  mailbox: {
    required: ['imap_host', 'imap_user', 'imap_password', 'email'],
    optional: ['imap_port', 'smtp_host', 'smtp_port'],
  },
  ssh_key: { required: ['private_key'], optional: ['public_key', 'user', 'hosts'] },
  totp: { required: ['seed'], optional: ['digits', 'period', 'algorithm'] },
  certificate: { required: ['certificate'], optional: ['private_key', 'chain'] },
  secure_note: { required: ['text'], optional: [] },
  // ADR-904 stage S2b: the owner's Telegram account; the agent tool's sign-in (`vault telegram`) fills it
  telegram_account: { required: ['api_id', 'api_hash', 'session'], optional: [] },
};
/** The fields that are integers, with their bounds; every other field is a text of 1 to `MAX_FIELD` characters. */
export const NUMBERS: Readonly<Record<string, readonly [number, number]>> = {
  imap_port: [1, 65535],
  smtp_port: [1, 65535],
  digits: [6, 8],
  period: [1, 3600],
};
/** Fields whose text has several lines (a key, a certificate, a note, known_hosts lines). */
export const MULTILINE = new Set(['private_key', 'public_key', 'hosts', 'certificate', 'chain', 'text']);
export const MAX_FIELD = 16384;
export const NAME_RE = /^[ -~]{1,120}$/;
export const TAG_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
export const MAX_TAGS = 20;
export const MAX_PURPOSE = 500;

const length = (text: string): number => [...text].length;

export const isVaultKind = (value: unknown): value is VaultKind => (KINDS as readonly unknown[]).includes(value);

/** The text fields of a fixed form, with the patterns of their contract (`contracts/vault/telegram_account.json`;
 *  `agent_platform.vault.PATTERNS`). */
export const PATTERNS: Readonly<Record<string, RegExp>> = {
  api_id: /^[1-9][0-9]{0,9}$/,
  api_hash: /^[0-9a-f]{32}$/,
  session: /^1[A-Za-z0-9_-]{340,380}={0,2}$/,
};

function validField(name: string, value: unknown): boolean {
  const bounds = NUMBERS[name];
  if (bounds !== undefined)
    return Number.isSafeInteger(value) && (value as number) >= bounds[0] && (value as number) <= bounds[1];
  const pattern = PATTERNS[name];
  if (pattern !== undefined) return typeof value === 'string' && pattern.test(value);
  return typeof value === 'string' && length(value) > 0 && length(value) <= MAX_FIELD;
}

/** `fields` is an object of exactly the kind's required and some of its optional fields, each of its form. */
export function validFields(kind: VaultKind, fields: unknown): boolean {
  if (!isRecord(fields)) return false;
  const { required, optional } = FIELDS[kind];
  const names = Object.keys(fields);
  return (
    required.every((name) => Object.hasOwn(fields, name)) &&
    names.every((name) => required.includes(name) || optional.includes(name)) &&
    names.every((name) => validField(name, fields[name]))
  );
}

export const isVaultName = (value: unknown): value is string =>
  typeof value === 'string' && NAME_RE.test(value) && value.trim() !== '';
export const isPurpose = (value: unknown): value is string =>
  typeof value === 'string' && length(value) > 0 && length(value) <= MAX_PURPOSE;
export const isTags = (value: unknown): value is string[] =>
  Array.isArray(value) &&
  value.length <= MAX_TAGS &&
  value.every((tag) => typeof tag === 'string' && TAG_RE.test(tag)) &&
  new Set(value).size === value.length;

/** A body of `contracts/vault/<kind>.json` (`agent_platform.vault.valid_body`). */
export function validBody(kind: VaultKind, body: unknown): body is VaultBody {
  if (!isRecord(body)) return false;
  const keys = Object.keys(body);
  if (!keys.includes('name') || !keys.includes('fields')) return false;
  if (!keys.every((key) => ['name', 'purpose', 'tags', 'fields'].includes(key))) return false;
  return (
    isVaultName(body.name) &&
    (body.purpose === undefined || isPurpose(body.purpose)) &&
    (body.tags === undefined || isTags(body.tags)) &&
    validFields(kind, body.fields)
  );
}

export interface VaultBody {
  readonly name: string;
  readonly purpose?: string;
  readonly tags?: readonly string[];
  readonly fields: Readonly<Record<string, string | number>>;
}

/** A field as typed in a form: a number field as its digits, every other field as it is (a key keeps its spaces). */
export function fieldValue(name: string, text: string): string | number {
  return NUMBERS[name] !== undefined && /^[0-9]{1,6}$/.test(text.trim()) ? Number(text.trim()) : text;
}

// --- collections ---

/** A collection the user can see: its scope, the scope's ID, its organization (null for the personal one) and whether
 *  the user writes it. */
export interface Collection {
  readonly scope: VaultScope;
  readonly scopeId: string;
  readonly org: string | null;
  readonly writable: boolean;
}

/** The collections of the user (module comment): the personal one first, then per organization of `GET /v1/me` with a
 *  verified, unblocked log its own collection and the collections of its workgroups the user reads. */
export function collections(state: Pick<StoreState, 'me' | 'orgs'>): Collection[] {
  const { userId, profile } = state.me;
  if (userId === null) return [];
  const found: Collection[] = [{ scope: CRED, scopeId: userId, org: null, writable: true }];
  for (const { org_id: org } of meOrgs(profile)) {
    const entry = orgEntry(state.orgs, org);
    if (entry.log === null || entry.blocked !== null) continue;
    const verified = entry.log.state;
    if (verified.member(userId) === null) continue;
    found.push({ scope: ORG, scopeId: org, org, writable: verified.isAdmin(userId) });
    for (const wg of verified.workgroups.keys()) {
      if (verified.wgAccess(userId, wg) === null) continue;
      found.push({ scope: WG, scopeId: wg, org, writable: verified.canWriteWg(userId, wg) });
    }
  }
  return found;
}

/** A stable key of a collection (for a choice in the view). */
export const collectionKey = (collection: Pick<Collection, 'scope' | 'scopeId'>): string =>
  `${collection.scope}:${collection.scopeId}`;

// --- the hub's metadata ---

export interface Policy {
  readonly wgs: readonly string[];
  /** null: every task of those workgroups. */
  readonly tasks: readonly string[] | null;
  /** null: every tool. */
  readonly tools: readonly VaultTool[] | null;
}

/** The owner's release of an item into the VMs of one task (ADR-904 decision 3, S1c; `confirm` of S1d). */
export interface VmRelease {
  readonly taskId: string;
  readonly until: string;
  readonly setBy: string;
  readonly confirm: boolean;
  readonly sessions: readonly string[];
}

/** An item of `GET /v1/vault/items` (the `vault_item` object of the contracts). */
export interface Meta {
  readonly id: string;
  readonly scope: VaultScope;
  readonly scopeId: string;
  readonly org: string | null;
  readonly kind: VaultKind;
  readonly version: number;
  readonly epoch: number;
  readonly expiresAt: string | null;
  readonly revokedAt: string | null;
  readonly updatedAt: string | null;
  readonly policy: Policy;
  readonly vm: VmRelease | null;
  readonly record: unknown;
}

const isText = (value: unknown): value is string => typeof value === 'string';
const optionalText = (value: unknown): string | null => (isText(value) ? value : null);
const texts = (value: unknown): string[] | null =>
  Array.isArray(value) && value.every(isText) ? (value as string[]) : null;

function policyOf(value: unknown): Policy | null {
  if (!isRecord(value)) return null;
  const wgs = texts(value.wgs);
  const tasks = value.tasks === null ? null : texts(value.tasks);
  const tools = value.tools === null ? null : texts(value.tools);
  if (wgs === null || (value.tasks !== null && tasks === null) || (value.tools !== null && tools === null)) return null;
  return { wgs, tasks, tools: tools as VaultTool[] | null };
}

function vmOf(value: unknown): VmRelease | null {
  if (!isRecord(value) || !isText(value.task_id) || !isText(value.until) || !isText(value.set_by)) return null;
  return {
    taskId: value.task_id,
    until: value.until,
    setBy: value.set_by,
    confirm: value.confirm === true,
    sessions: texts(value.sessions) ?? [],
  };
}

/** The metadata of one item of the hub's answer; a malformed one is `unavailable` (the hub broke its contract). */
export function metaOf(item: unknown): Meta {
  const policy = isRecord(item) ? policyOf(item.policy) : null;
  if (
    !isRecord(item) ||
    !isText(item.id) ||
    policy === null ||
    !(SCOPES as readonly unknown[]).includes(item.scope) ||
    !isText(item.scope_id) ||
    !isVaultKind(item.kind) ||
    !Number.isSafeInteger(item.version) ||
    !Number.isSafeInteger(item.epoch)
  ) {
    throw new HubError('unavailable', 200);
  }
  return {
    id: item.id,
    scope: item.scope as VaultScope,
    scopeId: item.scope_id,
    org: optionalText(item.org_id),
    kind: item.kind,
    version: item.version as number,
    epoch: item.epoch as number,
    expiresAt: optionalText(item.expires_at),
    revokedAt: optionalText(item.revoked_at),
    updatedAt: optionalText(item.updated_at),
    policy,
    vm: vmOf(item.vm),
    record: item.record,
  };
}

const seg = encodeURIComponent;

/** The hub's figures of a collection (`counts` of `GET /v1/vault/items`): every item and the revoked ones among them,
 *  counted by the hub over the whole collection - the client counts nothing (CONTRIBUTING.md, "The frontend shows what
 *  the database holds"). */
export interface VaultCounts {
  readonly items: number;
  readonly revoked: number;
}

const countOf = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;

function countsOf(value: unknown): VaultCounts {
  const items = isRecord(value) ? countOf(value.items) : null;
  const revoked = isRecord(value) ? countOf(value.revoked) : null;
  if (items === null || revoked === null) throw new HubError('unavailable', 200);
  return { items, revoked };
}

/** Every item of a collection and the hub's figures of it: `GET /v1/vault/items` page by page along `next_before`
 *  until the hub names none, the figures of the last page read; a cursor that is no text or repeats is `unavailable` (a
 *  hub cannot keep the browser looping), and so is a page without its figures. With `first` only that many items, the
 *  newest, in one request. */
export async function listCollection(
  context: RequestsContext,
  collection: Pick<Collection, 'scope' | 'scopeId'>,
  first?: number,
): Promise<{ readonly items: Meta[]; readonly counts: VaultCounts }> {
  const items: Meta[] = [];
  const seen = new Set<string>();
  const query = new URLSearchParams({
    scope: collection.scope,
    scope_id: collection.scopeId,
    limit: String(first ?? PAGE),
  });
  for (;;) {
    const answer = await context.client.request('GET', `/v1/vault/items?${query.toString()}`);
    if (!isRecord(answer) || !Array.isArray(answer.items)) throw new HubError('unavailable', 200);
    items.push(...answer.items.map(metaOf));
    const counts = countsOf(answer.counts);
    const cursor = answer.next_before;
    if (first !== undefined || cursor === null || cursor === undefined) return { items, counts };
    if (!isText(cursor) || seen.has(cursor)) throw new HubError('unavailable', 200);
    seen.add(cursor);
    query.set('before', cursor);
  }
}

/** Every item of a collection (`listCollection` without the figures). */
export async function listItems(
  context: RequestsContext,
  collection: Pick<Collection, 'scope' | 'scopeId'>,
): Promise<Meta[]> {
  return (await listCollection(context, collection)).items;
}

/** `GET /v1/vault/items/{id}`. */
export async function fetchItem(context: RequestsContext, id: string): Promise<Meta> {
  return metaOf(await context.client.request('GET', `/v1/vault/items/${seg(id)}`));
}

// --- keys ---

interface Me {
  readonly userId: string;
  readonly identity: Identity;
}

function me(store: Store): Me {
  const { userId, identity } = store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  return { userId, identity };
}

/** The verified log of an organization's collection (`log_empty` or the block's code otherwise). */
function logOf(store: Store, org: string | null): { log: VerifiedLog; keys: ReadonlyMap<string, Secret> } {
  const entry = orgEntry(store.getState().orgs, org ?? '');
  if (entry.blocked !== null) refuse(entry.blocked.code);
  if (entry.log === null) refuse('log_empty');
  return { log: entry.log, keys: entry.keys };
}

/** The key of `author` from the newest state of the verified log in which it was a writer of the collection (a
 *  workgroup: `write` access; an organization: an admin) while the collection's key epoch was the record's `epoch`. */
export function writerKey(
  log: VerifiedLog,
  collection: Pick<Collection, 'scope' | 'scopeId'>,
  author: unknown,
  epoch: unknown,
): Uint8Array | null {
  for (const state of [...log.states].reverse()) {
    const principal = state.principals.get(author as string);
    if (principal === undefined || state.epoch(collection.scope, collection.scopeId) !== epoch) continue;
    const writes =
      collection.scope === WG
        ? state.wgAccess(principal.id, collection.scopeId) === WRITE
        : state.isAdmin(principal.id);
    if (writes) return b64uDecode(principal.sig);
  }
  return null;
}

/** The keys an item of `collection` is opened with: the user's `CK`s (`opening` of `listOwnKeys`) for the personal
 *  collection, the organization's scope keys otherwise. */
export interface Openers {
  readonly cred: readonly OwnKey[];
}

/** The `CK`s the personal collection opens with (none needed for another collection). */
export async function openers(context: RequestsContext, collection: Pick<Collection, 'scope'>): Promise<Openers> {
  if (collection.scope !== CRED) return { cred: [] };
  const { userId, identity } = me(context.store);
  return { cred: (await listOwnKeys(context, userId, identity)).opening };
}

/** The checked header and body of an item (module comment). */
export async function openItem(
  context: RequestsContext,
  meta: Meta,
  keys: Openers,
): Promise<{ header: Fields; body: VaultBody }> {
  const { store } = context;
  const { userId, identity } = me(store);
  const record = meta.record;
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : null;
  const personal = meta.scope === CRED;
  if (
    header === null ||
    header.id !== meta.id ||
    header.scope !== meta.scope ||
    header.scope_id !== meta.scopeId ||
    header.kind !== meta.kind ||
    personal !== (meta.org === null) ||
    (personal && meta.scopeId !== userId)
  ) {
    refuse('header_invalid');
  }
  const scoped = personal ? null : logOf(store, meta.org);
  const sigKey = personal
    ? selfWrapperKey(store, userId, identity, header.author)
    : writerKey(scoped!.log, meta, header.author, header.epoch);
  if (sigKey === null) refuse('author_not_writer');
  const checked = await verifyItem(record, sigKey);
  const epoch = checked.epoch as number;
  const scopeKey = personal
    ? keys.cred.find((key) => key.epoch === epoch)?.key
    : scoped!.keys.get(epochKey(meta.scope, meta.scopeId, epoch));
  if (scopeKey === undefined) refuse('epoch_stale');
  const body = parseJson(await openRecord(scopeKey, record, sigKey));
  if (!validBody(meta.kind, body)) refuse('params_invalid');
  return { header: checked, body };
}

// --- the view's list ---

export type VaultStatus = 'verified' | 'unverifiable';

/** What the view shows of an item: its metadata and, when it opens, name, purpose and tags - never a field. */
export interface VaultEntry {
  readonly meta: Omit<Meta, 'record'>;
  readonly status: VaultStatus;
  /** The code of an `unverifiable` item. */
  readonly code: string | null;
  readonly name: string | null;
  readonly purpose: string | null;
  readonly tags: readonly string[];
  /** The fields the item holds (their names only), for the edit form and the reveal choice. */
  readonly fields: readonly string[];
}

/** What the view reads of a collection: its entries and the hub's figures of it. */
export interface VaultRead {
  readonly entries: readonly VaultEntry[];
  readonly counts: VaultCounts;
}

/** Every item of a collection - with `first` only the newest of them -, opened and checked, with the hub's figures: the
 *  view's entries (module comment), in the hub's order (newest created first). */
export async function readVault(context: RequestsContext, collection: Collection, first?: number): Promise<VaultRead> {
  const { items, counts } = await listCollection(context, collection, first);
  return { entries: await entriesOf(context, collection, items), counts };
}

/** Every item of a collection, opened and checked (`readVault` without the figures). */
export async function loadVault(context: RequestsContext, collection: Collection): Promise<VaultEntry[]> {
  return entriesOf(context, collection, await listItems(context, collection));
}

/** One item, opened and checked (`GET /v1/vault/items/{id}`). */
export async function readVaultItem(context: RequestsContext, id: string): Promise<VaultEntry> {
  const meta = await fetchItem(context, id);
  return (await entriesOf(context, meta, [meta]))[0]!;
}

async function entriesOf(
  context: RequestsContext,
  collection: Pick<Collection, 'scope'>,
  items: Meta[],
): Promise<VaultEntry[]> {
  const keys = items.length === 0 ? { cred: [] } : await openers(context, collection);
  const entries: VaultEntry[] = [];
  for (const meta of items) {
    const { record: _record, ...shown } = meta;
    try {
      const { body } = await openItem(context, meta, keys);
      entries.push({
        meta: shown,
        status: 'verified',
        code: null,
        name: body.name,
        purpose: body.purpose ?? null,
        tags: body.tags ?? [],
        fields: Object.keys(body.fields).sort(),
      });
    } catch (error) {
      entries.push({
        meta: shown,
        status: 'unverifiable',
        code: requestErrorCode(error),
        name: null,
        purpose: null,
        tags: [],
        fields: [],
      });
    }
  }
  return entries;
}

// --- writes ---

interface SealingKey {
  readonly epoch: number;
  readonly key: Secret;
}

/** The newest key epoch of the collection and its key (`epoch_stale`, or `rotation_pending` while a rotation of the
 *  workgroup or organization is owed: a member that left could still read it, `agent_platform.orgs.seal_epoch`). */
async function sealingKeyOf(
  context: RequestsContext,
  collection: Pick<Collection, 'scope' | 'scopeId' | 'org'>,
): Promise<SealingKey> {
  const { store } = context;
  if (collection.scope === CRED) {
    const { userId, identity } = me(store);
    const latest = sealingKey(store, await listOwnKeys(context, userId, identity));
    return { epoch: latest.epoch, key: latest.key };
  }
  const { log, keys } = logOf(store, collection.org);
  const owed = log.state.pendingScopes().some(([scope, id]) => scope === collection.scope && id === collection.scopeId);
  if (owed) refuse('rotation_pending');
  const epoch = log.state.epoch(collection.scope, collection.scopeId);
  const key = keys.get(epochKey(collection.scope, collection.scopeId, epoch));
  if (key === undefined) refuse('epoch_stale');
  return { epoch, key };
}

/** Seals `body` as version + 1 of the item `(id, kind)` and stores it at `version`; null after a concurrent write. */
async function sealPut(
  context: RequestsContext,
  collection: Pick<Collection, 'scope' | 'scopeId'>,
  item: { readonly id: string; readonly kind: VaultKind },
  body: VaultBody,
  options: { readonly version: number; readonly expiresAt: string | null; readonly key: SealingKey },
): Promise<number | null> {
  const { userId, identity } = me(context.store);
  const header = newHeader({
    id: item.id,
    scope: collection.scope,
    scope_id: collection.scopeId,
    kind: item.kind,
    version: options.version + 1,
    epoch: options.key.epoch,
    author: userId,
    ts: formatTime(context.now()),
  });
  const record: Sealed = await sealItem(options.key.key, header, bodyJson(body), identity.sig.privateKey);
  const put: Record<string, unknown> = { record, expected_version: options.version };
  if (options.expiresAt !== null) put.expires_at = options.expiresAt;
  try {
    const answer = await context.client.request('PUT', `/v1/vault/items/${seg(item.id)}`, { body: put });
    if (!isRecord(answer) || answer.version !== options.version + 1) throw new HubError('unavailable', 200);
    return options.version + 1;
  } catch (error) {
    if (error instanceof HubError && CONCURRENT.has(error.code)) return null;
    throw error;
  }
}

/** An expiry in header time, or null; `params_invalid` for a text that is no time. */
export function expiryOf(text: string | null): string | null {
  if (text === null || text.trim() === '') return null;
  try {
    return formatTime(parseTime(text.trim()));
  } catch {
    return refuse('params_invalid');
  }
}

export interface NewItem {
  readonly kind: VaultKind;
  readonly name: string;
  readonly purpose: string | null;
  readonly tags: readonly string[];
  readonly fields: Readonly<Record<string, string | number>>;
  readonly expiresAt: string | null;
}

function bodyOf(kind: VaultKind, input: Omit<NewItem, 'kind' | 'expiresAt'>): VaultBody {
  const body: VaultBody = {
    name: input.name,
    ...(input.purpose !== null && input.purpose !== '' && { purpose: input.purpose }),
    ...(input.tags.length > 0 && { tags: [...input.tags] }),
    fields: { ...input.fields },
  };
  if (!validBody(kind, body)) refuse('params_invalid');
  return body;
}

/** A new item in a collection the user writes; returns its ID. */
export async function addItem(context: RequestsContext, collection: Collection, input: NewItem): Promise<string> {
  const body = bodyOf(input.kind, input);
  const id = uuid7(context.now());
  const key = await sealingKeyOf(context, collection);
  const stored = await sealPut(context, collection, { id, kind: input.kind }, body, {
    version: 0,
    expiresAt: input.expiresAt,
    key,
  });
  if (stored === null) refuse('version_conflict');
  return id;
}

/** What a change of an item - its rotation - sets (the agent tool's `vault rotate --merge [--expires]`): `fields`
 *  replaces only the fields it names (an empty form field keeps the stored value, which the view never holds); an
 *  absent `expiresAt` keeps the stored expiry - as the tool, a change never removes it. Name, purpose and tags stay as
 *  they were written. */
export interface ItemChange {
  readonly fields: Readonly<Record<string, string | number>>;
  readonly expiresAt?: string;
}

/** Changes an item - new values of its fields, its expiry - as version + 1 under the collection's newest key (module
 *  comment); returns the new version. */
export async function updateItem(context: RequestsContext, id: string, change: ItemChange): Promise<number> {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const meta = await fetchItem(context, id);
    if (meta.revokedAt !== null) refuse('conflict');
    const { body } = await openItem(context, meta, await openers(context, meta));
    const next: VaultBody = { ...body, fields: { ...body.fields, ...change.fields } };
    if (!validBody(meta.kind, next)) refuse('params_invalid');
    const collection = { scope: meta.scope, scopeId: meta.scopeId, org: meta.org };
    const stored = await sealPut(context, collection, meta, next, {
      version: meta.version,
      expiresAt: change.expiresAt ?? meta.expiresAt,
      key: await sealingKeyOf(context, collection),
    });
    if (stored !== null) return stored;
  }
  return refuse('version_conflict');
}

/** The value of one field of an item of the user's personal collection, on the user's explicit request (module
 *  comment): `forbidden` for an item of another collection, `not_found` for a field it does not hold. */
export async function revealField(context: RequestsContext, id: string, field: string): Promise<string> {
  const meta = await fetchItem(context, id);
  if (meta.scope !== CRED) refuse('forbidden');
  const { body } = await openItem(context, meta, await openers(context, meta));
  if (!Object.hasOwn(body.fields, field)) refuse('not_found');
  return String(body.fields[field]);
}

/** `POST /v1/vault/items/{id}/revoke`: no device gets the item again; returns the hub's time of the revocation. */
export async function revokeItem(context: RequestsContext, id: string): Promise<string | null> {
  const answer = await context.client.request('POST', `/v1/vault/items/${seg(id)}/revoke`, { body: {} });
  return isRecord(answer) ? optionalText(answer.revoked_at) : null;
}

/** The workgroups, tasks and tools that may use an item (ADR-101 decision 4); the hub checks the rest (a personal item
 *  only in workgroups of the user's private organization where the user alone writes, ADR-904 decision 13). */
export async function setPolicy(context: RequestsContext, id: string, policy: Policy): Promise<Policy> {
  const wgs = [...new Set(policy.wgs)].sort();
  const tasks = policy.tasks === null ? null : [...new Set(policy.tasks)].sort();
  const tools = policy.tools === null ? null : [...new Set(policy.tools)].sort();
  if (
    wgs.length > MAX_POLICY_WGS ||
    !wgs.every(isUuid7) ||
    (tasks !== null && (tasks.length > MAX_POLICY_TASKS || !tasks.every(isUuid7))) ||
    (tools !== null && !tools.every((tool) => (TOOLS as readonly string[]).includes(tool)))
  ) {
    refuse('params_invalid');
  }
  const answer = await context.client.request('PUT', `/v1/vault/items/${seg(id)}/policy`, {
    body: { policy: { wgs, tasks, tools } },
  });
  const stored = isRecord(answer) ? policyOf(answer.policy) : null;
  if (stored === null) throw new HubError('unavailable', 200);
  return stored;
}

/** The release of an item into the work and test VMs of one task of the user for 1 to 480 minutes, optionally with the
 *  confirmation per session of SSH forwarding (ADR-904 decisions 3 and 9), or its end (`null`). */
export async function setVmRelease(
  context: RequestsContext,
  id: string,
  release: { readonly taskId: string; readonly minutes: number; readonly confirm: boolean } | null,
): Promise<VmRelease | null> {
  if (
    release !== null &&
    (!isUuid7(release.taskId) ||
      !Number.isSafeInteger(release.minutes) ||
      release.minutes < 1 ||
      release.minutes > MAX_VM_MINUTES)
  ) {
    refuse('params_invalid');
  }
  const body =
    release === null
      ? { task_id: null }
      : { task_id: release.taskId, minutes: release.minutes, confirm: release.confirm };
  const answer = await context.client.request('PUT', `/v1/vault/items/${seg(id)}/vm`, { body });
  return isRecord(answer) ? vmOf(answer.vm) : null;
}

/** Confirms one session of the released task for SSH forwarding while the release asks for it (ADR-904 decision 9). */
export async function confirmSession(
  context: RequestsContext,
  id: string,
  sessionId: string,
): Promise<VmRelease | null> {
  if (!isUuid7(sessionId)) refuse('params_invalid');
  const answer = await context.client.request('PUT', `/v1/vault/items/${seg(id)}/vm/sessions/${seg(sessionId)}`, {
    body: {},
  });
  return isRecord(answer) ? vmOf(answer.vm) : null;
}

// --- after a rotation of `CK` ---

/** What a re-seal did: how many items it sealed again, and the IDs of the items it left for the agent tool because
 *  neither the user nor a current agent of the user wrote them (`author_not_writer`). */
export interface Resealed {
  readonly resealed: number;
  readonly left: readonly string[];
}

/** The personal items under an older epoch than the newest own `CK` that the user or a current agent of the user
 *  wrote, sealed again under the newest `CK` (module comment). An item of another author - a disconnected, removed or
 *  replaced agent - is never re-signed here: it is left for `agent-platform credentials rotate` and named in `left`. An
 *  item that does not open otherwise stays as it is (the view names it), and so does one a concurrent write changed
 *  (the next run sees it again); another refusal of the hub is raised once every other item was tried. */
export async function resealPersonalVault(context: RequestsContext): Promise<Resealed> {
  const { store } = context;
  const { userId, identity } = store.getState().me;
  const none: Resealed = { resealed: 0, left: [] };
  if (userId === null || identity === null) return none;
  const listed = (await listItems(context, { scope: CRED, scopeId: userId })).filter((meta) => meta.revokedAt === null);
  if (listed.length === 0) return none;
  const owned = await listOwnKeys(context, userId, identity);
  let latest: OwnKey;
  try {
    latest = sealingKey(store, owned);
  } catch {
    // no own key, or one only an agent wrapped while a log is missing or blocked: a later run re-seals
    return none;
  }
  const keys = { cred: owned.opening };
  const key = { epoch: latest.epoch, key: latest.key };
  let done = 0;
  const left: string[] = [];
  let failure: unknown = null;
  for (const meta of listed) {
    if (meta.epoch >= latest.epoch) continue;
    let body: VaultBody;
    try {
      body = (await openItem(context, meta, keys)).body;
    } catch (error) {
      if (requestErrorCode(error) === 'author_not_writer') left.push(meta.id);
      continue;
    }
    try {
      if (
        (await sealPut(context, meta, meta, body, { version: meta.version, expiresAt: meta.expiresAt, key })) !== null
      )
        done += 1;
    } catch (error) {
      failure ??= error;
    }
  }
  if (failure !== null) throw failure;
  return { resealed: done, left };
}
