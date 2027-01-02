// The device-request client (06-web.md sections 8.1 and 8.2, 03-api.md section 4.10, 04-crypto.md section 4.5): a
// user asks one execution device to act for them (GitHub connect, Claude login, credential checks). The hub only
// relays opaque envelopes; everything is checked here.
//
// - `eligibleDevices`: `GET /v1/me/devices` – the devices the hub offers (assigned to a workgroup in which the user is
//   a member), with presence and what each can serve (`can`); `devicesFor` the same for a purpose in the hub's order
//   with the device it prefers (E-58: the hub chooses, the browser checks the device's keys below).
// - `deviceKeys`: the device's X25519 and Ed25519 keys come from the **verified** membership logs (for platform devices
//   the keys of their platform certification, kept in the log state), never from the hub: the device must be an
//   active device assigned to a workgroup the user can access (the `cred` readers of the user, 04-crypto.md §5.2a) and
//   its certification must not have ended (`excluded`). Anything else is `device_not_assigned`.
// - `prepareRequest`: a fresh request ID, the header (`follows` = `""` or the original request), the body checked
//   against the kind (`bodies.ts`), sealed with HPKE to the device and signed with the user identity. The prepared
//   request is kept by the caller: a retry posts the identical envelope (the hub answers `replayed`).
// - `submitRequest`: `POST /v1/device-requests {envelope}` (plus `slot` for a root request with a subject – the
//   subscription a login of either program fills, KOR-73 – so roots of different slots run side by side). The browser
//   connects no company account (ADR-681, the agent tool stores a GitHub App); it names an organization (`org_id`) only
//   for a request about that organization's subscription (ADR-1892, `org` of `prepareRequest`).
// - ADR-1892: a request with `org` (`claude.login`, `program.login`, `mailbox.check`, `vnc.open` of an organization's
//   subscription, by an active admin) goes to a device that reads the organization's key in its verified log
//   (`orgDeviceKeys`), its sealed body names the organization (`owner`) and the hub gets `org_id`; a follow-up takes
//   the organization of its root, so the code, the click into a check for humans and the relay of an admin's login
//   reach the same device.
// - `readRequest`: `GET /v1/device-requests/{id}` – state and responses. Every response must be signed by the device
//   of the request, name this request (`in_reply_to`), this user, device and kind, carry the `seq` it is listed under,
//   open with the user's X25519 key and hold a body that the contracts allow for the kind. A response that fails any
//   of this is kept as `unverifiable` with its code (never shown as content); the flow treats it as no answer. The
//   picture of a check for humans is no response (the hub stores no pictures, ADR-100 amendment of 2026-12-12): the
//   view's relayed `picture` is checked the same way (`openPicture`) and kept only when it verifies.
//
// WEB-10 builds the Claude login and the credential checks on the same functions.
import { b64uDecode } from '../encoding/b64u';
import { uuid7 } from '../encoding/ids';
import { bodyJson, parseJson } from '../encoding/json';
import { formatTime, parseTime } from '../encoding/time';
import { CryptoError } from '../crypto/errors';
import type { Fields } from '../crypto/fields';
import { ENC_ALG, type Envelope, openResponse, sealRequest, verifyResponse } from '../crypto/request';
import { DEVICE } from '../log/state';
import { credReaders } from '../log/wraps';
import { HubError, type SignedClient } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { Store } from '../store/store';
import { orgDeviceKeys } from '../credentials/orgkeys';
import {
  checkLoginPicture,
  checkResponseBody,
  type LoginPicture,
  type RequestKind,
  type ResponseBody,
  validRequestBody,
} from './bodies';

export interface RequestsContext {
  readonly store: Store;
  readonly client: Pick<SignedClient, 'request'>;
  readonly now: () => number;
}

/** A refused request flow step with a catalog code. */
export class RequestError extends Error {
  readonly code: string;

  constructor(code: string) {
    super(code);
    this.name = 'RequestError';
    this.code = code;
  }
}

/** The catalog code of any failure of a request step. */
export function requestErrorCode(error: unknown): string {
  if (error instanceof RequestError || error instanceof HubError || error instanceof CryptoError) return error.code;
  return 'unavailable';
}

function refuse(code: string): never {
  throw new RequestError(code);
}

// --- devices ---

/** An item of `GET /v1/me/devices` (one per device and org). */
export interface EligibleDevice {
  readonly device_id: string;
  readonly kind: string;
  readonly org_id: string;
  readonly wg_ids: readonly string[];
  readonly online: boolean;
  readonly last_seen_at: string | null;
  /** What the device announced on its live channel (KOR-65: the GitHub ways it runs); absent from older hubs. */
  readonly features?: readonly string[];
  /** The purposes the device can serve, as the hub computes them from its features (E-58). */
  readonly can: readonly Capability[];
  /** With a workgroup in the query: the device is assigned to it for the user. */
  readonly in_wg?: boolean;
}

/** What a device can serve (`can` of `GET /v1/me/devices`, 03-api.md section 4.1). */
export type Capability =
  | 'github_sign_in'
  | 'github_oauth_app'
  | 'subscription_login'
  | 'subscription_parallel'
  | 'subscription_screen'
  /** The second agent program's subscription login (`program.login`): the device announced `login.program`. */
  | 'program_login'
  /** ... with the options of the first program's (own mailbox, registration, side by side): `login.program_options`. */
  | 'program_parallel'
  /** ... and its screen (`vnc`). */
  | 'program_screen'
  /** The GitHub approval of a release (`github.release_review`, ADR-1821 section 7). */
  | 'release_review'
  /** An act of the person on GitHub through their own account (`github.person_act`, ADR-3726). */
  | 'person_act';

/**
 * What the hub chooses a device for (`purpose` of `GET /v1/me/devices`); `credential_check` for `credential.check` and
 * `mailbox.check` (ADR-538 step P1: a central executor takes it in place of a platform device).
 */
export type Purpose = Capability | 'request' | 'credential_check' | 'model_access';

const isTexts = (value: unknown): value is readonly string[] =>
  Array.isArray(value) && value.every((item) => typeof item === 'string');

const isEligible = (value: unknown): value is EligibleDevice =>
  isRecord(value) &&
  typeof value.device_id === 'string' &&
  typeof value.kind === 'string' &&
  typeof value.org_id === 'string' &&
  isTexts(value.wg_ids) &&
  typeof value.online === 'boolean' &&
  (value.last_seen_at === null || typeof value.last_seen_at === 'string') &&
  (value.features === undefined || isTexts(value.features)) &&
  isTexts(value.can) &&
  (value.in_wg === undefined || typeof value.in_wg === 'boolean');

/** `GET /v1/me/devices[?purpose=…]`; a malformed answer is `unavailable`. */
async function listDevices(context: RequestsContext, target: string): Promise<Record<string, unknown>> {
  const body = await context.client.request('GET', target);
  if (!isRecord(body) || !Array.isArray(body.devices) || !body.devices.every(isEligible)) {
    throw new HubError('unavailable', 200);
  }
  return body;
}

/** `GET /v1/me/devices`; a malformed answer is `unavailable`. */
export async function eligibleDevices(context: RequestsContext): Promise<EligibleDevice[]> {
  return (await listDevices(context, '/v1/me/devices')).devices as EligibleDevice[];
}

/** The devices for a purpose in the hub's order and the device it prefers (null: none). */
export interface DevicesFor {
  readonly devices: readonly EligibleDevice[];
  readonly preferred: string | null;
}

/**
 * `GET /v1/me/devices?purpose=…[&org=][&wg=][&task=]`: the hub orders the devices for the purpose and names the one
 * it prefers (03-api.md section 4.1, E-58: the browser chooses no device itself); a malformed answer is `unavailable`.
 */
export async function devicesFor(
  context: RequestsContext,
  purpose: Purpose,
  scope: { readonly org?: string; readonly wg?: string; readonly task?: string } = {},
): Promise<DevicesFor> {
  const query = new URLSearchParams({ purpose });
  for (const name of ['org', 'wg', 'task'] as const) {
    const value = scope[name];
    if (value !== undefined) query.set(name, value);
  }
  const body = await listDevices(context, `/v1/me/devices?${query.toString()}`);
  if (body.preferred !== null && typeof body.preferred !== 'string') throw new HubError('unavailable', 200);
  return { devices: body.devices as EligibleDevice[], preferred: body.preferred };
}

export interface DeviceKeys {
  readonly device: string;
  /** b64u X25519 public key (requests are sealed to it). */
  readonly kem: string;
  /** b64u Ed25519 public key (responses are signed with it). */
  readonly sig: string;
}

/** The keys of `device` from the verified logs, or null if the user may not address it (module comment). */
export function deviceKeys(store: Store, device: string): DeviceKeys | null {
  const { userId } = store.getState().me;
  const { orgs } = store.getState();
  if (userId === null) return null;
  const platform = orgs.platform?.state ?? null;
  for (const entry of Object.values(orgs.byId)) {
    const state = entry.log?.state;
    if (state === undefined || entry.blocked !== null) continue;
    const found = state.member(device);
    if (found === null || found.kind !== DEVICE) continue;
    const excluded = platform === null ? [] : platform.excluded(state);
    if (found.platformSeq !== null && platform === null) continue;
    if (credReaders([state], userId, excluded).has(device)) return { device, kem: found.kem, sig: found.sig };
  }
  return null;
}

// --- requests ---

export interface PreparedRequest {
  readonly id: string;
  readonly kind: RequestKind;
  readonly follows: string;
  readonly device: DeviceKeys;
  readonly envelope: Envelope;
  /** The subject of a root request, posted in plaintext (KOR-73, ADR-100 section 2). */
  readonly slot?: string;
  /** The organization whose subscription the request is about (ADR-1892), posted as `org_id`. */
  readonly org?: string;
}

export interface RequestInput {
  readonly device: string;
  readonly kind: RequestKind;
  readonly body: unknown;
  /** The original request of a follow-up message (same kind). */
  readonly follows?: PreparedRequest;
  /** `slot` of `POST /v1/device-requests` (a root only; KOR-73). */
  readonly slot?: string;
  /** The organization whose subscription the root request is about (ADR-1892; a follow-up takes its root's). */
  readonly org?: string;
}

/** The kinds a request may name an organization's subscription for (ADR-1892, `agent_hub.requests.store.ORG_KINDS`). */
export const ORG_REQUEST_KINDS: readonly RequestKind[] = ['claude.login', 'program.login', 'mailbox.check', 'vnc.open'];

/** Seals a request (module comment); `params_invalid` for a body the kind does not allow. */
export async function prepareRequest(context: RequestsContext, input: RequestInput): Promise<PreparedRequest> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  if (
    input.follows !== undefined &&
    (input.follows.kind !== input.kind || input.follows.device.device !== input.device)
  )
    refuse('request_invalid');
  if (input.slot !== undefined && input.follows !== undefined) refuse('request_invalid');
  // a follow-up names the organization of its root, never another one (ADR-1892)
  if (input.follows !== undefined && input.org !== undefined && input.org !== input.follows.org)
    refuse('request_invalid');
  const org = input.follows !== undefined ? input.follows.org : input.org;
  if (org !== undefined && !ORG_REQUEST_KINDS.includes(input.kind)) refuse('request_invalid');
  const body = org === undefined || !isRecord(input.body) ? input.body : { ...input.body, owner: org };
  if (!validRequestBody(input.kind, body, input.follows !== undefined)) refuse('params_invalid');
  const device =
    (org === undefined ? deviceKeys(context.store, input.device) : orgDeviceKeys(context.store, org, input.device)) ??
    refuse('device_not_assigned');
  const now = context.now();
  const header = {
    v: 1,
    id: uuid7(now),
    user: userId,
    device: input.device,
    kind: input.kind,
    follows: input.follows?.id ?? '',
    ts: formatTime(now),
    enc_alg: ENC_ALG,
  };
  const envelope = await sealRequest(header, b64uDecode(device.kem), bodyJson(body), identity.sig.privateKey);
  return {
    id: header.id,
    kind: input.kind,
    follows: header.follows,
    device,
    envelope,
    ...(input.slot !== undefined && { slot: input.slot }),
    ...(org !== undefined && { org }),
  };
}

/** `POST /v1/device-requests` (with `slot` when the request names one, `org_id` for an organization's subscription);
 *  returns the request state. */
export async function submitRequest(context: RequestsContext, prepared: PreparedRequest): Promise<string> {
  const body = {
    envelope: prepared.envelope,
    ...(prepared.slot !== undefined && { slot: prepared.slot }),
    ...(prepared.org !== undefined && { org_id: prepared.org }),
  };
  const answer = await context.client.request('POST', '/v1/device-requests', { body });
  if (!isRecord(answer) || answer.request_id !== prepared.id || typeof answer.state !== 'string') {
    throw new HubError('unavailable', 200);
  }
  return answer.state;
}

export type OpenedResponse =
  | {
      readonly seq: number;
      readonly status: 'verified';
      readonly final: boolean;
      /** The device's time of the response (`header.ts`, Unix ms). */
      readonly at: number;
      readonly body: ResponseBody;
    }
  | { readonly seq: number; readonly status: 'unverifiable'; readonly code: string };

export interface RequestView {
  readonly id: string;
  /** `pending`, `delivered`, `answered`, `failed` or `expired` (hub state). */
  readonly state: string;
  /** Unix ms of the hub's expiry of the request. */
  readonly expiresAt: number;
  /** Ascending by `seq`. */
  readonly responses: readonly OpenedResponse[];
  /** The relayed picture of a check for humans of a subscription login (`openPicture`); null or absent without a
   * verified one. */
  readonly picture?: LoginPicture | null;
  /** An automatic login that waits for memory on its device (`agent_hub.requests.places`); null or absent when it does
   * not wait. */
  readonly waits?: Waits | null;
}

/** Since when a login waits (Unix ms) and its place in the queue, both as the hub stored them. */
export interface Waits {
  readonly since: number;
  readonly place: number;
}

/** `waits` of `GET /v1/device-requests/{id}`; an older hub sends none, and a malformed one is no answer. */
function readWaits(value: unknown): Waits | null {
  if (value === undefined || value === null) return null;
  if (!isRecord(value) || !Number.isSafeInteger(value.place)) throw new HubError('unavailable', 200);
  return { since: readTime(value.since), place: value.place as number };
}

function readTime(value: unknown): number {
  try {
    return parseTime(value);
  } catch {
    throw new HubError('unavailable', 200);
  }
}

function checkResponseHeader(header: Fields, prepared: PreparedRequest, userId: string, seq: number): void {
  const expected = {
    in_reply_to: prepared.id,
    user: userId,
    device: prepared.device.device,
    kind: prepared.kind,
    seq,
  };
  for (const [field, value] of Object.entries(expected)) if (header[field] !== value) refuse('header_invalid');
}

async function openOne(context: RequestsContext, prepared: PreparedRequest, item: unknown): Promise<OpenedResponse> {
  const seq = isRecord(item) && Number.isSafeInteger(item.seq) ? (item.seq as number) : 0;
  const { userId, identity } = context.store.getState().me;
  try {
    if (seq < 1 || userId === null || identity === null) refuse('header_invalid');
    const envelope = (item as Record<string, unknown>).envelope;
    const sig = b64uDecode(prepared.device.sig);
    const header = await verifyResponse(envelope, sig);
    checkResponseHeader(header, prepared, userId, seq);
    const plaintext = await openResponse(identity.kem, envelope, sig);
    const body = checkResponseBody(prepared.kind, parseJson(plaintext)) ?? refuse('params_invalid');
    return { seq, status: 'verified', final: header.final === true, at: parseTime(header.ts), body };
  } catch (error) {
    return { seq, status: 'unverifiable', code: requestErrorCode(error) };
  }
}

/** `GET /v1/device-requests/{id}` with every response checked and opened (module comment). */
export async function readRequest(context: RequestsContext, prepared: PreparedRequest): Promise<RequestView> {
  const view = await context.client.request('GET', `/v1/device-requests/${encodeURIComponent(prepared.id)}`);
  if (
    !isRecord(view) ||
    view.request_id !== prepared.id ||
    view.kind !== prepared.kind ||
    view.device_id !== prepared.device.device ||
    typeof view.state !== 'string' ||
    !Array.isArray(view.responses)
  ) {
    throw new HubError('unavailable', 200);
  }
  const expiresAt = readTime(view.expires_at);
  const waits = readWaits(view.waits);
  const opened = await Promise.all(view.responses.map((item) => openOne(context, prepared, item)));
  const responses = opened.sort((a, b) => a.seq - b.seq);
  const picture = await openPicture(context, prepared, view.picture);
  return { id: prepared.id, state: view.state, expiresAt, responses, picture, waits };
}

/** The kinds a device sends a picture for (`agent_hub.requests.store.PICTURE_KINDS`). */
const PICTURE_KINDS: readonly RequestKind[] = ['claude.login', 'program.login'];

/**
 * The relayed picture of a check for humans (`picture` of `GET /v1/device-requests/{id}`, ADR-100 amendment of
 * 2026-12-12: the hub stores no pictures and only relays the newest one): checked like a response whose `seq` is its
 * `frame` and that is not final, opened with the user's key, its plaintext the picture body of the same frame.
 * Absent (an older hub), null or failing any check: null - a picture is never shown unverified.
 */
async function openPicture(
  context: RequestsContext,
  prepared: PreparedRequest,
  item: unknown,
): Promise<LoginPicture | null> {
  const { userId, identity } = context.store.getState().me;
  if (!PICTURE_KINDS.includes(prepared.kind)) return null;
  if (!isRecord(item) || userId === null || identity === null) return null;
  try {
    const frame = item.frame;
    const sig = b64uDecode(prepared.device.sig);
    const header = await verifyResponse(item.envelope, sig);
    checkResponseHeader(header, prepared, userId, frame as number);
    if (header.final !== false) return null;
    const picture = checkLoginPicture(parseJson(await openResponse(identity.kem, item.envelope, sig)));
    return picture !== null && picture.frame === frame ? picture : null;
  } catch {
    return null;
  }
}

/** The newest verified response body, and whether it ended the flow. */
export function latestResponse(view: RequestView): Extract<OpenedResponse, { status: 'verified' }> | null {
  const verified = view.responses.filter((item) => item.status === 'verified');
  return verified.at(-1) ?? null;
}
