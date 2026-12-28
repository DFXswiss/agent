// The deploy targets of a workgroup (ADR-849 section 4; 03-api.md section 4.21): only public values and a sealed record
// at the hub, the twin of `agent_hub.deploy.targets` and `agent_hub.deploy.record`.
//
// - Plaintext at the hub: the target's ID, its workgroup, the device's `ssh-ed25519` line (`device_sig`, without a
//   comment), the device's and the reader's X25519 keys (`device_kem`, `reader_kem`, 32 bytes b64u), the people to ask
//   (`ask`, at most 20) with the row's `version`, who created and changed it and when, and when it was retired.
// - Sealed under the workgroup key `WK` as the record of 04-crypto.md section 4.4b (`FORMAT`): `{"header": {v, alg, id,
//   wg, epoch, author, ts, salt, nonce}, "ct", "sig"}` with `k = HKDF(WK_epoch, salt, info = P || "deploy-target")` and
//   `sig = Ed25519_author(P || "deploy-target-sig\0" || canonical(header) || ct)`; its body is `{label, repository,
//   environment: "prd", branch: "main", target, reader_sk, release?}`, where `release: true` marks the one target whose
//   gate runs the one-step release (only DFXswiss/agent with agent-core/agent-hub). The hub never sees any of it.
// - `prepareTarget` makes the reader key pair in the browser and the three fingerprints a person compares with the
//   gate's installer at the device (section 3.1), before anything is stored. `sealTarget` seals the request once;
//   `storeTarget` sends it, and a retry after a lost reply sends the same request again (the hub answers a repeat with
//   the same ID). `targetsPage` opens one page of the workgroup's targets (a target that does not open is listed with
//   its reason), `findTarget` the newest one that fits; `retireTarget` retires one (E-66: kept, never deleted);
//   `changeAsk` changes the people to ask at the version the page read.
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import { hkdfAesKey, SALT_BYTES } from '../crypto/kdf';
import { type KeyPair, RAW_KEY_BYTES, x25519KeyPair } from '../crypto/keys';
import { label as protocolLabel } from '../crypto/labels';
import type { Secret } from '../crypto/secret';
import * as signed from '../crypto/signed';
import { random } from '../crypto/subtle';
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { equalBytes } from '../encoding/bytes';
import { isUuid7, uuid7 } from '../encoding/ids';
import { bodyJson, isPlainObject, parseJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { epochKey, WG, WRITE } from '../log/state';
import type { VerifiedLog } from '../log/verify';
import { HubError } from '../net/signedFetch';
import { RequestError, requestErrorCode, type RequestsContext } from '../requests/client';
import { orgEntry } from '../store/slices/orgs';
import { b64, ed25519KeyBlob, fingerprint, parseEd25519Line, x25519Fingerprint } from './sshsig';

export const RECORD_INFO = 'deploy-target';
export const RECORD_ALG = 'A256GCM-HKDF';
const RECORD_SIG = 'deploy-target-sig\0';
const HEADER_KEYS = ['v', 'alg', 'id', 'wg', 'epoch', 'author', 'ts', 'salt', 'nonce'];
const BODY_KEYS = ['branch', 'environment', 'label', 'reader_sk', 'repository', 'target'];
const MAX_EPOCH = 2 ** 31 - 1;
const MAX_CT_BYTES = 4096;
/** The people to ask of one target, at most (the hub's bound). */
export const MAX_ASK = 20;
/** The longest label (`agent_hub.deploy.record.MAX_LABEL`). */
export const MAX_LABEL = 100;
/** The forms of a repository and of a target string the receiving device's gate takes (`agent_hub.deploy.record`). */
export const REPO_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
export const TARGET_RE = /^[a-z0-9][a-z0-9.-]{0,62}(\/[a-z0-9@][a-z0-9.@-]{0,62}){1,3}$/;
/** A printable label: no control, format, separator or unassigned character except the plain space (Python's
 *  `str.isprintable`). */
const LABEL_RE = /^(?:[^\p{C}\p{Z}]| )+$/u;
/** The one environment and branch of ADR-849 (production only, Q5). */
export const ENVIRONMENT = 'prd';
export const BRANCH = 'main';
/** The one target of the one-step release (`agent_hub.deploy.record.RELEASE_*`). */
export const RELEASE_REPOSITORY = 'DFXswiss/agent';
export const RELEASE_TARGET = 'agent-core/agent-hub';
/** The pages of one search for a target, at most (as many targets each as the hub gives by itself). */
export const MAX_PAGES = 25;
const DEVICE_LINE = /^ssh-ed25519 [A-Za-z0-9+/]{68}$/;

/** The record format (04-crypto.md section 4.4b). */
export const FORMAT: signed.Format = {
  checkHeader(value: unknown): F.Fields {
    const header = F.headerDict(value, HEADER_KEYS);
    F.literal(header.v, 1);
    F.literal(header.alg, RECORD_ALG);
    F.uuid(header.id);
    F.uuid(header.wg);
    F.requireInt(header.epoch, 1, MAX_EPOCH);
    F.uuid(header.author);
    F.time(header.ts);
    F.b64uBytes(header.salt, SALT_BYTES);
    F.b64uBytes(header.nonce, 12);
    return header;
  },
  deriveKey: (scopeKey: Secret, salt: Uint8Array) => {
    if (scopeKey.length !== 32 || salt.length !== SALT_BYTES) fail('header_invalid');
    return hkdfAesKey(scopeKey, protocolLabel(RECORD_INFO), salt);
  },
  sigLabel: RECORD_SIG,
  maxCt: () => MAX_CT_BYTES,
};

/** What a person enters for a new target. */
export interface TargetDraft {
  readonly label: string;
  readonly repository: string;
  readonly target: string;
  /** The device's `ssh-ed25519` line as the gate's installer printed it (a comment is dropped). */
  readonly deviceSig: string;
  /** The device's X25519 receive key, 32 bytes b64u. */
  readonly deviceKem: string;
  readonly ask: readonly string[];
}

/** The sealed part of a target. */
export interface TargetSecret {
  readonly label: string;
  readonly repository: string;
  readonly environment: string;
  readonly branch: string;
  readonly target: string;
  /** Whether this target's gate runs the one-step release of DFXswiss/agent. */
  readonly release: boolean;
}

/** A target ready to store: its keys and the three fingerprints of section 3.1, shown before it is stored. */
export interface PreparedTarget {
  readonly id: string;
  readonly draft: TargetDraft;
  /** The device line without a comment, as the hub keeps it. */
  readonly deviceLine: string;
  readonly deviceKey: Uint8Array;
  readonly deviceKem: Uint8Array;
  readonly readerKem: Uint8Array;
  readonly readerSk: Uint8Array;
  readonly fingerprints: Fingerprints;
}

/** The sealed request of a new target: sent again unchanged after a lost reply. */
export interface TargetRequest {
  readonly id: string;
  readonly body: {
    readonly record: signed.Sealed;
    readonly device_sig: string;
    readonly device_kem: string;
    readonly reader_kem: string;
    readonly ask: readonly string[];
  };
}

/** The fingerprints a person compares with the installer's output at the device. */
export interface Fingerprints {
  readonly deviceSig: string;
  readonly deviceKem: string;
  readonly reader: string;
}

/** One target of the workgroup, opened. */
export interface DeployTarget {
  readonly id: string;
  readonly wg: string;
  readonly deviceSigLine: string;
  readonly deviceKey: Uint8Array;
  readonly deviceKem: Uint8Array;
  readonly readerKem: Uint8Array;
  /** The people to ask, only the first ones where the read asked for so many (`targetsPage`). */
  readonly ask: readonly string[];
  /** How many people the target asks, as the hub counts them. */
  readonly asked: number;
  readonly version: number;
  readonly createdBy: string;
  readonly createdAt: string;
  readonly retiredAt: string | null;
  readonly fingerprints: Fingerprints;
  /** The opened record, or null with the reason it did not open (`code`). */
  readonly secret: TargetSecret | null;
  readonly code: string | null;
  /** The reader's key pair, only for a record that opened. */
  readonly reader: KeyPair | null;
}

/** The line an operator installs as `/etc/dfx-deploy-gate/reader.pub`: b64u of the reader's 32 bytes. */
export const readerLine = (target: Pick<DeployTarget, 'readerKem'>): string => b64uEncode(target.readerKem);

/** Whether a repository and gate target are the one of the one-step release. */
export const isRelease = (repository: string, target: string): boolean =>
  repository === RELEASE_REPOSITORY && target === RELEASE_TARGET;

function refuse(code: string): never {
  throw new RequestError(code);
}

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};

const enc = encodeURIComponent;

const validLabel = (value: unknown): value is string =>
  typeof value === 'string' && [...value].length <= MAX_LABEL && LABEL_RE.test(value);

const validAsk = (ask: unknown): ask is string[] =>
  Array.isArray(ask) && ask.length <= MAX_ASK && ask.every(isUuid7) && new Set(ask).size === ask.length;

/** The three fingerprints of section 3.1. */
export async function fingerprintsOf(
  deviceKey: Uint8Array,
  deviceKem: Uint8Array,
  readerKem: Uint8Array,
): Promise<Fingerprints> {
  return {
    deviceSig: await fingerprint(ed25519KeyBlob(deviceKey)),
    deviceKem: await x25519Fingerprint(deviceKem),
    reader: await x25519Fingerprint(readerKem),
  };
}

/** Checks a draft (`params_invalid` for a field the gate or the hub would refuse) and makes the reader's key pair. */
export async function prepareTarget(
  draft: TargetDraft,
  now: number,
  readerSk: Uint8Array = random(RAW_KEY_BYTES),
): Promise<PreparedTarget> {
  if (!validLabel(draft.label) || !REPO_RE.test(draft.repository) || !TARGET_RE.test(draft.target)) {
    refuse('params_invalid');
  }
  if (!validAsk(draft.ask)) refuse('params_invalid');
  let deviceKey: Uint8Array;
  let deviceKem: Uint8Array;
  try {
    deviceKey = parseEd25519Line(draft.deviceSig.trim());
    deviceKem = b64uDecode(draft.deviceKem.trim(), RAW_KEY_BYTES);
  } catch {
    return refuse('params_invalid');
  }
  const reader = await x25519KeyPair(readerSk);
  return {
    id: uuid7(now),
    draft: { ...draft, deviceKem: draft.deviceKem.trim() },
    deviceLine: `ssh-ed25519 ${b64(ed25519KeyBlob(deviceKey))}`,
    deviceKey,
    deviceKem,
    readerKem: reader.publicKey,
    readerSk,
    fingerprints: await fingerprintsOf(deviceKey, deviceKem, reader.publicKey),
  };
}

function logOf(
  context: Pick<RequestsContext, 'store'>,
  org: string,
): { log: VerifiedLog; keys: ReadonlyMap<string, Secret> } {
  const entry = orgEntry(context.store.getState().orgs, org);
  if (entry.blocked !== null) refuse(entry.blocked.code);
  if (entry.log === null) refuse('log_empty');
  return { log: entry.log, keys: entry.keys };
}

/** The signing key of `author` from the newest state in which it wrote to `wg` at the record's `epoch`. */
function writerKey(log: VerifiedLog, wg: string, author: unknown, epoch: unknown): Uint8Array | null {
  for (const state of [...log.states].reverse()) {
    const principal = state.principals.get(author as string);
    if (principal === undefined || state.epoch(WG, wg) !== epoch) continue;
    if (state.wgAccess(principal.id, wg) === WRITE) return b64uDecode(principal.sig);
  }
  return null;
}

/** Seals the record of a prepared target under the workgroup key's current epoch, as the signed-in writer. */
export async function sealTarget(
  context: RequestsContext,
  org: string,
  wg: string,
  prepared: PreparedTarget,
): Promise<TargetRequest> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) return refuse('unauthorized');
  const { log, keys } = logOf(context, org);
  if (!log.state.canWriteWg(userId, wg)) refuse('forbidden');
  if (log.state.pendingScopes().some(([scope, id]) => scope === WG && id === wg)) refuse('rotation_pending');
  const epoch = log.state.epoch(WG, wg);
  const key = keys.get(epochKey(WG, wg, epoch));
  if (key === undefined) return refuse('epoch_stale');
  const { draft } = prepared;
  const body = {
    branch: BRANCH,
    environment: ENVIRONMENT,
    label: draft.label,
    reader_sk: b64uEncode(prepared.readerSk),
    repository: draft.repository,
    target: draft.target,
    ...(isRelease(draft.repository, draft.target) && { release: true }),
  };
  const fields = { v: 1, alg: RECORD_ALG, id: prepared.id, wg, epoch, author: userId, ts: formatTime(context.now()) };
  const record = await signed.seal(FORMAT, key, fields, bodyJson(body), identity.sig.privateKey);
  return {
    id: prepared.id,
    body: {
      record,
      device_sig: prepared.deviceLine,
      device_kem: draft.deviceKem,
      reader_kem: b64uEncode(prepared.readerKem),
      ask: [...draft.ask],
    },
  };
}

/** Stores a sealed target (`POST /v1/workgroups/{wg}/deploy-targets` -> `{id}`), then reads and opens it. A repeat of
 *  the same request answers the same ID, so a retry after a lost reply sends `request` unchanged. */
export async function storeTarget(
  context: RequestsContext,
  org: string,
  wg: string,
  request: TargetRequest,
): Promise<DeployTarget> {
  const answer = await context.client.request('POST', `/v1/workgroups/${enc(wg)}/deploy-targets`, {
    body: request.body,
  });
  if (!isPlainObject(answer) || answer.id !== request.id) return invalid();
  const opened = await loadTarget(context, org, wg, request.id);
  if (opened.secret === null) return invalid();
  return opened;
}

/** The plaintext row of a target, checked strictly (`deploy-target-get.response.json`). */
function rowOf(value: unknown, wg: string) {
  if (!isPlainObject(value)) return invalid();
  const { id, device_sig: sig, device_kem: kem, reader_kem: reader, ask, version } = value;
  const { created_by: by, created_at: at, updated_by: changer, updated_at: changed } = value;
  const retired = value.retired_at ?? null;
  const asked = value.ask_total ?? (Array.isArray(ask) ? ask.length : null);
  if (!isUuid7(id) || value.wg !== wg || typeof sig !== 'string' || !DEVICE_LINE.test(sig)) return invalid();
  if (!isUuid7(by) || !isUuid7(changer) || !validAsk(ask)) return invalid();
  if (!Number.isSafeInteger(asked) || (asked as number) < ask.length) return invalid();
  if (!Number.isSafeInteger(version) || (version as number) < 1) return invalid();
  let deviceKey: Uint8Array;
  let deviceKem: Uint8Array;
  let readerKem: Uint8Array;
  try {
    F.time(at);
    F.time(changed);
    if (retired !== null) F.time(retired);
    deviceKey = parseEd25519Line(sig);
    deviceKem = b64uDecode(kem, RAW_KEY_BYTES);
    readerKem = b64uDecode(reader, RAW_KEY_BYTES);
  } catch {
    return invalid();
  }
  return {
    id,
    sig,
    ask,
    asked: asked as number,
    version: version as number,
    by,
    at: at as string,
    retired: retired as string | null,
    deviceKey,
    deviceKem,
    readerKem,
    record: value.record,
  };
}

/** Opens the record of one row: the author wrote to the workgroup at its epoch, the body has its exact form, the
 *  reader's private key belongs to `reader_kem`. A record that does not open leaves `secret` null with its code. */
export async function openTarget(
  context: Pick<RequestsContext, 'store'>,
  org: string,
  wg: string,
  value: unknown,
): Promise<DeployTarget> {
  const row = rowOf(value, wg);
  const base = {
    id: row.id,
    wg,
    deviceSigLine: row.sig,
    deviceKey: row.deviceKey,
    deviceKem: row.deviceKem,
    readerKem: row.readerKem,
    ask: row.ask,
    asked: row.asked,
    version: row.version,
    createdBy: row.by,
    createdAt: row.at,
    retiredAt: row.retired,
    fingerprints: await fingerprintsOf(row.deviceKey, row.deviceKem, row.readerKem),
  };
  try {
    const { secret, reader } = await openRecord(context, org, wg, row.id, row.record, row.readerKem);
    return { ...base, secret, reader, code: null };
  } catch (caught) {
    return { ...base, secret: null, reader: null, code: requestErrorCode(caught) };
  }
}

/** The body of a record (`agent_hub.deploy.record.check_body`); `header_invalid` for anything else. */
function bodyOf(value: unknown): Omit<TargetSecret, 'environment' | 'branch'> & { readonly readerSk: unknown } {
  if (!isPlainObject(value)) return fail('header_invalid');
  const { release, ...rest } = value;
  const body = F.requireKeys(rest, BODY_KEYS);
  F.literal(body.environment, ENVIRONMENT);
  F.literal(body.branch, BRANCH);
  const { label, repository, target } = body;
  if (!validLabel(label)) fail('header_invalid');
  if (typeof repository !== 'string' || !REPO_RE.test(repository)) fail('header_invalid');
  if (typeof target !== 'string' || !TARGET_RE.test(target)) fail('header_invalid');
  // `release` is absent, or true for the one target of the one-step release
  if ('release' in value && !(release === true && isRelease(repository, target))) fail('header_invalid');
  return { label, repository, target, release: release === true, readerSk: body.reader_sk };
}

async function openRecord(
  context: Pick<RequestsContext, 'store'>,
  org: string,
  wg: string,
  id: string,
  record: unknown,
  readerKem: Uint8Array,
): Promise<{ secret: TargetSecret; reader: KeyPair }> {
  const { log, keys } = logOf(context, org);
  const header = isPlainObject(record) && isPlainObject(record.header) ? record.header : null;
  if (header === null || header.id !== id || header.wg !== wg) fail('header_invalid');
  const sigKey = writerKey(log, wg, header.author, header.epoch);
  if (sigKey === null) return refuse('author_not_writer');
  const scopeKey = keys.get(epochKey(WG, wg, header.epoch as number));
  if (scopeKey === undefined) return refuse('epoch_stale');
  const plain = await signed.open(FORMAT, scopeKey, record, sigKey);
  const { readerSk, ...secret } = bodyOf(parseJson(plain));
  const reader = await x25519KeyPair(b64uDecode(readerSk, RAW_KEY_BYTES));
  if (!equalBytes(reader.publicKey, readerKem)) fail('header_invalid');
  return { secret: { ...secret, environment: ENVIRONMENT, branch: BRANCH }, reader };
}

/** One target (`GET /v1/deploy-targets/{id}` -> `{target}`), opened. */
export async function loadTarget(context: RequestsContext, org: string, wg: string, id: string): Promise<DeployTarget> {
  const answer = await context.client.request('GET', `/v1/deploy-targets/${enc(id)}`);
  const opened = await openTarget(context, org, wg, isPlainObject(answer) ? answer.target : undefined);
  if (opened.id !== id) return invalid();
  return opened;
}

/** One page of the workgroup's targets, opened. */
export interface TargetPage {
  readonly targets: readonly DeployTarget[];
  /** The place of the next page, null after the last one. */
  readonly next: string | null;
  /** How many targets the workgroup has, retired ones included, null when it was not asked for (`total`); above
   *  `TARGETS_COUNTED` it says "more than" that bound. */
  readonly total: number | null;
}

/** How many targets one page asks for unless it names another number: the hub's own default. */
const TARGETS_PAGE = 20;

/** The most targets the hub counts exactly (`agent_hub.deploy.targets.TOTAL_MAX`): one more says that there are more. */
export const TARGETS_COUNTED = 200;

/** One page of the workgroup's targets, newest first, from the place `before`, with at most `people` people to ask of
 *  each (every one without it)
 *  (`GET /v1/workgroups/{wg}/deploy-targets?before=&limit=&total=&people=` -> `{targets, more, total?}`). */
export async function targetsPage(
  context: RequestsContext,
  org: string,
  wg: string,
  page: {
    readonly before?: string | null;
    readonly limit?: number;
    readonly total?: boolean;
    readonly people?: number;
  },
): Promise<TargetPage> {
  // the limit is always named, so the address never ends with a bare `?`: the signature covers the address, and the hub
  // sees one without a query without that mark
  const { before = null, limit = TARGETS_PAGE, total = false, people } = page;
  const query = new URLSearchParams({
    limit: String(limit),
    ...(before !== null && { before }),
    ...(total && { total: 'true' }),
    ...(people !== undefined && { people: String(people) }),
  });
  const answer = await context.client.request('GET', `/v1/workgroups/${enc(wg)}/deploy-targets?${query}`);
  if (!isPlainObject(answer) || !Array.isArray(answer.targets) || typeof answer.more !== 'boolean') return invalid();
  const count = total ? answer.total : null;
  if (count !== null && !(Number.isSafeInteger(count) && (count as number) >= answer.targets.length)) return invalid();
  const targets: DeployTarget[] = [];
  for (const row of answer.targets) targets.push(await openTarget(context, org, wg, row));
  const next = answer.more ? (targets.at(-1)?.id ?? null) : null;
  return { targets, next, total: count as number | null };
}

/** The newest target of the workgroup that `fits`, null for none: the hub's pages up to the first one, at most
 *  `MAX_PAGES`. A search that ends at this bound fails: "none" would say more than it knows. */
export async function findTarget(
  context: RequestsContext,
  org: string,
  wg: string,
  fits: (target: DeployTarget) => boolean,
): Promise<DeployTarget | null> {
  let before: string | null = null;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const { targets, next } = await targetsPage(context, org, wg, { before });
    const found = targets.find(fits);
    if (found !== undefined) return found;
    if (next === null) return null;
    before = next;
  }
  return invalid();
}

/** Retires a target (`POST /v1/deploy-targets/{id}/retire` -> `{}`) and reads it again; it stays readable. */
export async function retireTarget(context: RequestsContext, org: string, target: DeployTarget): Promise<DeployTarget> {
  await context.client.request('POST', `/v1/deploy-targets/${enc(target.id)}/retire`, { body: {} });
  const opened = await loadTarget(context, org, target.wg, target.id);
  if (opened.retiredAt === null) return invalid();
  return opened;
}

/** Changes the people to ask at the version the page read (`PUT /v1/deploy-targets/{id}/ask {ask,
 *  expected_version}` -> `{version}`), then reads the target again. */
export async function changeAsk(
  context: RequestsContext,
  org: string,
  target: DeployTarget,
  ask: readonly string[],
): Promise<DeployTarget> {
  if (!validAsk(ask)) refuse('params_invalid');
  const answer = await context.client.request('PUT', `/v1/deploy-targets/${enc(target.id)}/ask`, {
    body: { ask: [...ask], expected_version: target.version },
  });
  if (!isPlainObject(answer) || !Number.isSafeInteger(answer.version) || (answer.version as number) <= target.version) {
    return invalid();
  }
  return loadTarget(context, org, target.wg, target.id);
}
