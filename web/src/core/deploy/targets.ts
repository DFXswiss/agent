// The deploy targets of a workgroup (ADR-849 section 4): only public values and a sealed record at the hub.
//
// - Plaintext at the hub: the target's ID, its workgroup, the device's `ssh-ed25519` line (`device_sig`), the device's
//   and the reader's X25519 keys (`device_kem`, `reader_kem`, 32 bytes b64u), the people to ask (`ask`), who created it
//   and when, and when it was retired.
// - Sealed under the workgroup key `WK` as a record of the form of 04-crypto.md section 4.4 with the label
//   `deploy-target` (`FORMAT`): `{"header": {v, alg, id, wg, label, epoch, author, ts, salt, nonce}, "ct", "sig"}` with
//   `k = HKDF(WK_epoch, salt, info = P || "deploy-target")` and `sig = Ed25519_author(P || "deploy-target-sig\0" ||
//   canonical(header) || ct)`; its body holds the label, repository, environment (`prd`), branch (`main`), the gate's
//   target string and the reader's private key. The hub never sees any of them.
// - `prepareTarget` makes the reader key pair in the browser and the three fingerprints a person compares with the
//   gate's installer at the device (section 3.1), before anything is stored; `createTarget` seals and stores it;
//   `listTargets` opens every target of the workgroup (a target that does not open is listed with its reason);
//   `retireTarget` retires one (E-66: kept, never deleted).
//
// Routes (the hub's part is built against this module, see the pull request): `GET` and `POST
// /v1/workgroups/{wg}/deploy-targets`, `POST /v1/deploy-targets/{id}/retire`.
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import { hkdfAesKey, SALT_BYTES } from '../crypto/kdf';
import { type KeyPair, RAW_KEY_BYTES, x25519KeyPair } from '../crypto/keys';
import { label } from '../crypto/labels';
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
import { ed25519KeyBlob, fingerprint, parseEd25519Line, x25519Fingerprint } from './sshsig';

export const RECORD_LABEL = 'deploy-target';
export const RECORD_ALG = 'A256GCM-HKDF';
const RECORD_SIG = 'deploy-target-sig\0';
const HEADER_KEYS = ['v', 'alg', 'id', 'wg', 'label', 'epoch', 'author', 'ts', 'salt', 'nonce'];
const BODY_KEYS = ['branch', 'environment', 'label', 'reader_sk', 'repository', 'target', 'v'];
const MAX_CT_BYTES = 4096;
/** The people to ask of one target, at most. */
export const MAX_ASK = 50;
/** The gate's `REPO_RE` and `TARGET_RE` (`deploy_gate.py`). */
export const REPO_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
export const TARGET_RE = /^[a-z0-9][a-z0-9.-]{0,62}(\/[a-z0-9@][a-z0-9.@-]{0,62}){1,3}$/;
const LABEL_RE = /^[\x20-\x7e]{1,80}$/;
/** The one environment and branch of ADR-849 (production only, Q5). */
export const ENVIRONMENT = 'prd';
export const BRANCH = 'main';

/** The record format (04-crypto.md section 4.4 form, label `deploy-target`). */
export const FORMAT: signed.Format = {
  checkHeader(value: unknown): F.Fields {
    const header = F.headerDict(value, HEADER_KEYS);
    F.literal(header.v, 1);
    F.literal(header.alg, RECORD_ALG);
    F.uuid(header.id);
    F.uuid(header.wg);
    F.literal(header.label, RECORD_LABEL);
    F.requireInt(header.epoch, 1);
    F.uuid(header.author);
    F.time(header.ts);
    F.b64uBytes(header.salt, SALT_BYTES);
    F.b64uBytes(header.nonce, 12);
    return header;
  },
  deriveKey: (scopeKey: Secret, salt: Uint8Array) => {
    if (scopeKey.length !== 32 || salt.length !== SALT_BYTES) fail('header_invalid');
    return hkdfAesKey(scopeKey, label(RECORD_LABEL), salt);
  },
  sigLabel: RECORD_SIG,
  maxCt: () => MAX_CT_BYTES,
};

/** What a person enters for a new target. */
export interface TargetDraft {
  readonly label: string;
  readonly repository: string;
  readonly target: string;
  /** The device's `ssh-ed25519` line as the gate's installer printed it. */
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
}

/** A target ready to store: its keys and the three fingerprints of section 3.1, shown before it is stored. */
export interface PreparedTarget {
  readonly id: string;
  readonly draft: TargetDraft;
  readonly deviceKey: Uint8Array;
  readonly deviceKem: Uint8Array;
  readonly readerKem: Uint8Array;
  readonly readerSk: Uint8Array;
  readonly fingerprints: Fingerprints;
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
  readonly ask: readonly string[];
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

function refuse(code: string): never {
  throw new RequestError(code);
}

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};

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

/** Checks a draft (`params_invalid` for a field the gate would refuse) and makes the reader's key pair. */
export async function prepareTarget(
  draft: TargetDraft,
  now: number,
  readerSk: Uint8Array = random(RAW_KEY_BYTES),
): Promise<PreparedTarget> {
  if (!LABEL_RE.test(draft.label) || !REPO_RE.test(draft.repository) || !TARGET_RE.test(draft.target)) {
    refuse('params_invalid');
  }
  if (draft.ask.length > MAX_ASK || !draft.ask.every(isUuid7) || new Set(draft.ask).size !== draft.ask.length) {
    refuse('params_invalid');
  }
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
    draft: { ...draft, deviceSig: draft.deviceSig.trim(), deviceKem: draft.deviceKem.trim() },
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

/** Seals the record of a prepared target and stores it (`POST /v1/workgroups/{wg}/deploy-targets`). */
export async function createTarget(
  context: RequestsContext,
  org: string,
  wg: string,
  prepared: PreparedTarget,
): Promise<DeployTarget> {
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
    v: 1,
  };
  const fields = {
    v: 1,
    alg: RECORD_ALG,
    id: prepared.id,
    wg,
    label: RECORD_LABEL,
    epoch,
    author: userId,
    ts: formatTime(context.now()),
  };
  const record = await signed.seal(FORMAT, key, fields, bodyJson(body), identity.sig.privateKey);
  const answer = await context.client.request('POST', `/v1/workgroups/${encodeURIComponent(wg)}/deploy-targets`, {
    body: {
      id: prepared.id,
      device_sig: draft.deviceSig,
      device_kem: draft.deviceKem,
      reader_kem: b64uEncode(prepared.readerKem),
      ask: [...draft.ask],
      record,
    },
  });
  const row = isPlainObject(answer) ? answer.target : undefined;
  const opened = await openTarget(context, org, wg, row);
  if (opened.id !== prepared.id || opened.secret === null) return invalid();
  return opened;
}

/** The plaintext row of a target, checked strictly. */
function rowOf(value: unknown, wg: string) {
  if (!isPlainObject(value)) return invalid();
  const { id, device_sig: sig, device_kem: kem, reader_kem: reader, ask, created_by: by, created_at: at } = value;
  const retired = value.retired_at ?? null;
  if (!isUuid7(id) || value.wg !== wg || typeof sig !== 'string' || !isUuid7(by)) return invalid();
  if (!Array.isArray(ask) || ask.length > MAX_ASK || !ask.every(isUuid7)) return invalid();
  if (typeof at !== 'string' || !(retired === null || typeof retired === 'string')) return invalid();
  let deviceKey: Uint8Array;
  let deviceKem: Uint8Array;
  let readerKem: Uint8Array;
  try {
    F.time(at);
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
    ask: ask as string[],
    by,
    at,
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
  const body = F.requireKeys(parseJson(plain), BODY_KEYS);
  F.literal(body.v, 1);
  F.literal(body.environment, ENVIRONMENT);
  F.literal(body.branch, BRANCH);
  const { label: name, repository, target } = body;
  if (typeof name !== 'string' || !LABEL_RE.test(name)) fail('header_invalid');
  if (typeof repository !== 'string' || !REPO_RE.test(repository)) fail('header_invalid');
  if (typeof target !== 'string' || !TARGET_RE.test(target)) fail('header_invalid');
  const reader = await x25519KeyPair(b64uDecode(body.reader_sk, RAW_KEY_BYTES));
  if (!equalBytes(reader.publicKey, readerKem)) fail('header_invalid');
  return { secret: { label: name, repository, environment: ENVIRONMENT, branch: BRANCH, target }, reader };
}

/** Every target of the workgroup, opened, as the hub lists them (`GET /v1/workgroups/{wg}/deploy-targets`). */
export async function listTargets(context: RequestsContext, org: string, wg: string): Promise<DeployTarget[]> {
  const answer = await context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}/deploy-targets`);
  if (!isPlainObject(answer) || !Array.isArray(answer.targets)) return invalid();
  const targets: DeployTarget[] = [];
  for (const row of answer.targets) targets.push(await openTarget(context, org, wg, row));
  return targets;
}

/** Retires a target (`POST /v1/deploy-targets/{id}/retire`); it stays readable, it takes no entry any more. */
export async function retireTarget(context: RequestsContext, org: string, target: DeployTarget): Promise<DeployTarget> {
  const answer = await context.client.request('POST', `/v1/deploy-targets/${encodeURIComponent(target.id)}/retire`, {
    body: {},
  });
  const row = isPlainObject(answer) ? answer.target : undefined;
  const opened = await openTarget(context, org, target.wg, row);
  if (opened.id !== target.id || opened.retiredAt === null) return invalid();
  return opened;
}
