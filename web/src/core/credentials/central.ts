// The model-access records only the central executor opens (ADR-1027; ADR-538 sections 1 to 4, rule E-62, owner
// decision 1 of 2026-12-12): the API key and the subscription login of the families `openai` and `google`. Twin of
// `agent_hub.crypto.central_credential` (form) and the client of `agent_hub.model_credentials.routes`.
//
// - Such a record is never sealed under the user's `CK` (every eligible device holds it) but to the device key of every
//   valid central executor, one recipient entry each: `key = HPKE_seal(kem_device, info = P || "central-credential-key\0"
//   || canonical({device, id, kind, owner, version}), k)` with a fresh content key `k`, `ct = AES-GCM(HKDF(k, salt,
//   P || "central-credential"), body, AAD = canonical(header))`, signed by the user. The browser cannot open it again:
//   it shows what the hub lists (kind, version, times, usable), never a key.
// - `centralExecutors`: the executors the hub names (`GET /v1/me/model-credentials` `executors`) are taken only when the
//   browser verifies each itself (zero trust): the central certificate's root signature (`P || "central-cert\0"`)
//   under the pinned platform root key, a valid `device_certify` of the verified platform log made at or before the
//   certificate's `seq`, and the X25519 key of that certification equal to the one the hub sent - the record is sealed
//   to the log's key. One that fails is `device_not_assigned`, none at all `central_unavailable` (nothing is sealed).
// - `putModelCredential`: seals to exactly those executors and stores (`PUT /v1/me/model-credentials/{kind}`); an update
//   keeps the listed record ID. `409 version_conflict` and `conflict` (`recipients_stale`: the executors changed) are
//   retried once with a fresh list, only over the record that was listed first (`ReadFirst`).
// - `removeModelCredential`: `DELETE` (the hub hides the record, E-66; `404` counts as done).
// - `startModelCheck` / `startModelLogin`: the device requests `model.check {kind}` and `model.login {kind}` to the
//   central executor the hub prefers for the purpose `model_access` - never a runner device; without one
//   `central_unavailable`.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat } from '../encoding/bytes';
import { uuid7 } from '../encoding/ids';
import { bodyJson, canonical } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import { seal as hpkeSeal } from '../crypto/hpke';
import { hkdfAesKey, KEY_BYTES, SALT_BYTES } from '../crypto/kdf';
import { ed25519VerifyB64u } from '../crypto/keys';
import { label } from '../crypto/labels';
import { Secret } from '../crypto/secret';
import * as signed from '../crypto/signed';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { registerKind } from '../requests/bodies';
import {
  devicesFor,
  type PreparedRequest,
  prepareRequest,
  type RequestsContext,
  RequestError,
  submitRequest,
} from '../requests/client';
import type { Store } from '../store/store';
import { ReadFirst } from './records';

/** The feature of the hub these records belong to (`GET /v1/config` `features`, ADR-1027). */
export const MULTI_AGENT = 'multi_agent';
export const MODEL_KINDS = ['openai_api_key', 'openai_subscription', 'google_api_key', 'google_subscription'] as const;
export type ModelKind = (typeof MODEL_KINDS)[number];
export const isModelKind = (value: unknown): value is ModelKind => (MODEL_KINDS as readonly unknown[]).includes(value);
/** The kinds the user enters as a key; the other two come from a subscription login on the central executor. */
export const API_KEY_KINDS: readonly ModelKind[] = ['openai_api_key', 'google_api_key'];

export const VERSION = 1;
export const ALG = 'HPKE-A256GCM-HKDF';
export const HEADER_KEYS = [
  'v',
  'alg',
  'id',
  'owner',
  'kind',
  'version',
  'author',
  'ts',
  'recipients',
  'salt',
  'nonce',
];
export const MAX_RECIPIENTS = 16;
export const WRAPPED_KEY_BYTES = 32 + KEY_BYTES + 16;
export const MAX_CT_BYTES = 64 * 1024;
const LABEL_CONTENT = 'central-credential';
const LABEL_KEY = 'central-credential-key\0';
const LABEL_SIG = 'central-credential-sig\0';
const LABEL_CERT = 'central-cert\0';
const KEY_RE = /^[!-~]{1,4096}$/;

function refuse(code: string): never {
  throw new RequestError(code);
}

// --- the form ---

function checkRecipients(value: unknown): void {
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_RECIPIENTS) fail('header_invalid');
  const devices = value.map((entry) => F.uuid(F.requireKeys(entry, ['device', 'key']).device));
  if (devices.join(',') !== [...new Set(devices)].sort().join(',')) fail('header_invalid');
  for (const entry of value as F.Fields[]) F.b64uBytes(entry.key, WRAPPED_KEY_BYTES);
}

/** Exact key set, `v`, `alg`, `kind`, the recipients and the value formats (`header_invalid`). */
export function checkHeader(value: unknown): F.Fields {
  const header = F.headerDict(value, HEADER_KEYS);
  F.literal(header.v, VERSION);
  F.literal(header.alg, ALG);
  F.uuid(header.id);
  F.uuid(header.owner);
  if (!isModelKind(header.kind)) fail('header_invalid');
  F.requireInt(header.version, 1);
  F.uuid(header.author);
  F.time(header.ts);
  checkRecipients(header.recipients);
  F.b64uBytes(header.salt, SALT_BYTES);
  F.b64uBytes(header.nonce, 12);
  return header;
}

export const FORMAT: signed.Format = {
  checkHeader,
  deriveKey: async (key, salt) => {
    if (key.length !== KEY_BYTES || salt.length !== SALT_BYTES) fail('header_invalid');
    return hkdfAesKey(key, label(LABEL_CONTENT), salt);
  },
  sigLabel: LABEL_SIG,
  maxCt: () => MAX_CT_BYTES,
};

/** The HPKE `info` of one recipient entry. */
export function keyInfo(input: {
  device: string;
  id: string;
  kind: string;
  owner: string;
  version: number;
}): Uint8Array<ArrayBuffer> {
  return concat(label(LABEL_KEY), canonical(input));
}

export interface SealInput {
  readonly id: string;
  readonly owner: string;
  readonly kind: ModelKind;
  readonly version: number;
  readonly author: string;
  readonly ts: string;
  /** Device ID -> its X25519 public key (32 bytes). */
  readonly recipients: ReadonlyMap<string, Uint8Array>;
  readonly body: unknown;
  readonly signer: CryptoKey;
}

/** Seals `body` for the central executors (module comment). */
export async function sealCentralCredential(input: SealInput): Promise<signed.Sealed> {
  const key = Secret.random(KEY_BYTES);
  const devices = [...input.recipients.keys()].sort();
  const recipients = [];
  for (const device of devices) {
    const info = keyInfo({ device, id: input.id, kind: input.kind, owner: input.owner, version: input.version });
    const wrapped = await key.reveal((raw) => hpkeSeal(input.recipients.get(device)!, info, raw));
    recipients.push({ device, key: b64uEncode(wrapped) });
  }
  const fields = {
    v: VERSION,
    alg: ALG,
    id: input.id,
    owner: input.owner,
    kind: input.kind,
    version: input.version,
    author: input.author,
    ts: input.ts,
    recipients,
  };
  return signed.seal(FORMAT, key, fields, bodyJson(input.body), input.signer);
}

// --- the central executors ---

/** One central executor as the hub lists it (`GET /v1/me/model-credentials` `executors`). */
export interface ListedExecutor {
  readonly device: string;
  readonly kem: string;
  readonly certificate: unknown;
}

const isListedExecutor = (value: unknown): value is ListedExecutor =>
  isRecord(value) && typeof value.device === 'string' && typeof value.kem === 'string' && isRecord(value.certificate);

/** The verified X25519 key of one listed executor (module comment), or `device_not_assigned`. */
export async function verifiedExecutorKey(store: Store, item: ListedExecutor): Promise<Uint8Array> {
  const platform = store.getState().orgs.platform?.state ?? refuse('device_not_assigned');
  const certificate = item.certificate as Record<string, unknown>;
  const body = isRecord(certificate.cert) ? certificate.cert : refuse('device_not_assigned');
  if (body.v !== 1 || body.device !== item.device || !Number.isSafeInteger(body.seq)) refuse('device_not_assigned');
  try {
    const text = concat(label(LABEL_CERT), canonical({ device: body.device, seq: body.seq, v: body.v }));
    await ed25519VerifyB64u(b64uDecode(platform.root), certificate.sig, text);
  } catch {
    refuse('device_not_assigned');
  }
  const since = platform.devices.get(item.device);
  const found = since === undefined ? null : platform.certification(since);
  if (found === null || !platform.valid(found.seq) || found.seq > (body.seq as number) || found.kem !== item.kem) {
    refuse('device_not_assigned');
  }
  return b64uDecode(found.kem);
}

/** Every listed executor verified (module comment); `central_unavailable` without one. */
export async function centralExecutors(
  store: Store,
  executors: readonly ListedExecutor[],
): Promise<Map<string, Uint8Array>> {
  if (executors.length === 0) refuse('central_unavailable');
  const keys = new Map<string, Uint8Array>();
  for (const item of executors) keys.set(item.device, await verifiedExecutorKey(store, item));
  return keys;
}

// --- the records ---

/** An item of `GET /v1/me/model-credentials` `credentials`: what the hub holds, never a key. */
export interface ModelCredential {
  readonly id: string;
  readonly kind: ModelKind;
  readonly version: number;
  readonly usable: boolean;
  readonly recipients: readonly string[];
  readonly createdAt: string;
  readonly updatedAt: string;
}

export interface ModelCredentials {
  readonly credentials: readonly ModelCredential[];
  readonly executors: readonly ListedExecutor[];
}

const isListed = (value: unknown): boolean =>
  isRecord(value) &&
  typeof value.id === 'string' &&
  isModelKind(value.kind) &&
  Number.isSafeInteger(value.version) &&
  (value.version as number) >= 1 &&
  typeof value.usable === 'boolean' &&
  Array.isArray(value.recipients) &&
  value.recipients.every((device) => typeof device === 'string') &&
  typeof value.created_at === 'string' &&
  typeof value.updated_at === 'string';

/** `GET /v1/me/model-credentials`; a malformed answer is `unavailable`. */
export async function listModelCredentials(context: RequestsContext): Promise<ModelCredentials> {
  const body = await context.client.request('GET', '/v1/me/model-credentials');
  if (
    !isRecord(body) ||
    !Array.isArray(body.credentials) ||
    !body.credentials.every(isListed) ||
    !Array.isArray(body.executors) ||
    !body.executors.every(isListedExecutor)
  ) {
    throw new HubError('unavailable', 200);
  }
  const credentials = (body.credentials as Record<string, unknown>[]).map((item) => ({
    id: item.id as string,
    kind: item.kind as ModelKind,
    version: item.version as number,
    usable: item.usable as boolean,
    recipients: item.recipients as string[],
    createdAt: item.created_at as string,
    updatedAt: item.updated_at as string,
  }));
  return { credentials, executors: body.executors as ListedExecutor[] };
}

async function putOnce(
  context: RequestsContext,
  kind: ModelKind,
  body: unknown,
  read: ReadFirst,
): Promise<number> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const listed = await listModelCredentials(context);
  const stored = listed.credentials.find((item) => item.kind === kind);
  read.hold(stored?.id ?? null);
  const expected = stored?.version ?? 0;
  const record = await sealCentralCredential({
    id: stored?.id ?? uuid7(context.now()),
    owner: userId,
    kind,
    version: expected + 1,
    author: userId,
    ts: formatTime(context.now()),
    recipients: await centralExecutors(context.store, listed.executors),
    body,
    signer: identity.sig.privateKey,
  });
  const answer = await context.client.request('PUT', `/v1/me/model-credentials/${kind}`, {
    body: { record, expected_version: expected },
  });
  if (!isRecord(answer) || answer.version !== expected + 1) throw new HubError('unavailable', 200);
  return expected + 1;
}

/** Stores the API key of `kind` sealed to the central executors (module comment); the new version. */
export async function putModelCredential(context: RequestsContext, kind: ModelKind, key: string): Promise<number> {
  if (!API_KEY_KINDS.includes(kind) || !KEY_RE.test(key)) refuse('params_invalid');
  const body = { key };
  const read = new ReadFirst();
  try {
    return await putOnce(context, kind, body, read);
  } catch (error) {
    if (!(error instanceof HubError) || (error.code !== 'version_conflict' && error.code !== 'conflict')) throw error;
    return putOnce(context, kind, body, read);
  }
}

/** `DELETE /v1/me/model-credentials/{kind}` (`404` counts as done). */
export async function removeModelCredential(context: RequestsContext, kind: ModelKind): Promise<void> {
  try {
    await context.client.request('DELETE', `/v1/me/model-credentials/${kind}`);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
}

// --- check and subscription login on the central executor ---

// only the held family's login: the second program's is `program.login` under `CK` (the owner decision of 2026-12-14)
const SUBSCRIPTION_KINDS: readonly unknown[] = ['google_subscription'];
const URL_RE = /^https:\/\/[!-~]{1,2040}$/;
const USER_CODE_RE = /^[A-Za-z0-9-]{4,32}$/;
const keysAre = (value: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []) =>
  required.every((key) => Object.hasOwn(value, key)) &&
  Object.keys(value).every((key) => required.includes(key) || optional.includes(key));

registerKind('model.check', {
  request: (body, followUp) => !followUp && keysAre(body, ['kind']) && isModelKind(body.kind),
  response: (body) => body.step === 'done' && keysAre(body, ['step', 'valid']) && typeof body.valid === 'boolean',
});
registerKind('model.login', {
  request: (body, followUp) => !followUp && keysAre(body, ['kind']) && SUBSCRIPTION_KINDS.includes(body.kind),
  // the device-code login of the program: the address the person opens and, where the program shows one, its code;
  // `done` once the central executor stored the record (the token never reaches the browser)
  response: (body) =>
    (body.step === 'authorize' &&
      keysAre(body, ['step', 'url'], ['user_code']) &&
      typeof body.url === 'string' &&
      URL_RE.test(body.url) &&
      (body.user_code === undefined || (typeof body.user_code === 'string' && USER_CODE_RE.test(body.user_code)))) ||
    (body.step === 'done' && keysAre(body, ['step'])),
});

/** The central executor the hub prefers for `model_access`, or `central_unavailable`. */
export async function centralDevice(context: RequestsContext): Promise<string> {
  const { preferred } = await devicesFor(context, 'model_access');
  return preferred ?? refuse('central_unavailable');
}

async function start(context: RequestsContext, kind: 'model.check' | 'model.login', body: unknown) {
  const prepared: PreparedRequest = await prepareRequest(context, { device: await centralDevice(context), kind, body });
  await submitRequest(context, prepared);
  return prepared;
}

/** `model.check {kind}`: the central executor lists the provider's models with the stored record. */
export function startModelCheck(context: RequestsContext, kind: ModelKind): Promise<PreparedRequest> {
  return start(context, 'model.check', { kind });
}

/** `model.login {kind}`: the subscription login of the held family, run by the central executor in a login VM of its
 *  host; the hub refuses it with `owner_decision_open` until the owner decides (ADR-1027 section 12 b and c). */
export function startModelLogin(context: RequestsContext, kind: 'google_subscription'): Promise<PreparedRequest> {
  return start(context, 'model.login', { kind });
}
