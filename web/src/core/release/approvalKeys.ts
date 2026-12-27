// The keys the signed-in person can approve production with (ADR-849 section 5, 03-api.md section 4.1b): the passkeys
// they sign in with, and the dedicated approval passkeys they may create in addition, on the API
// `/v1/me/approval-passkeys`.
//
// - `loadApprovalKeys`: the first keys of `GET /v1/me/approval-passkeys` (at most ten, what a page that shows more than
//   the keys loads), checked strictly, with whether the hub has more; first the usable sign-in passkeys (most
//   recently used first, the hub's order), then the dedicated ones, and before them the key the person chose.
//   `loadEveryKey` reads every page of the same list, for the pages that list every key. Every key with its
//   allowed-signers line and its SHA-256 fingerprint as `ssh-keygen -l` prints it (`core/deploy/sshsig.ts`), for the
//   operators who allowlist it by hand on the target after comparing the fingerprint with the person outside the
//   platform.
// - `enrollApprovalKey`: creates a dedicated key, which nothing requires: a fresh assertion of one of the person's
//   sign-in passkeys (`me/recovery/begin`, KOR-01: a session alone adds no key), `register/begin {assertion}`, one
//   `create()` with personal user verification and `register/finish`. The hub's creation options are
//   checked before the authenticator is asked: ES256 only, a resident key and user verification required, no
//   extension (a dedicated key never has PRF), the purpose as the user's name, a user handle of its own, this
//   origin's RP ID.
//
// Nothing here signs: an approval is a separate ceremony over the release request, never an enrollment or a sign-in.
import { freshAssertion } from '../account/proof';
import { createCredential, type Credentials } from '../account/ceremony';
import type { SignedRequest } from '../account/recover';
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import { allowedSignersLine, fingerprint, skKeyBlob } from '../deploy/sshsig';
import { b64uDecode } from '../encoding/b64u';
import { isPlainObject } from '../encoding/json';
import { parseTime } from '../encoding/time';
import { attestationJson } from '../passkey/response';
import { ES256, TIMEOUT_MS } from '../passkey/options';

/** The approvals by distinct allowlisted keys a release needs (ADR-1821 section 4; the hub's `gate.REQUIRED`). */
export const REQUIRED_KEYS = 1;
/** The one release the one-step flow serves (the owner's narrow rule): the same-repository release of this repository
 *  from `staging` into `main`. Every other repository and base keeps its own way. */
export const RELEASE_REPO = 'dfxswiss/agent';
export const RELEASE_BASE = 'main';

/** Whether a live merge grant of `person` opens the one-step release flow: a release grant of exactly
 *  `RELEASE_REPO` into `RELEASE_BASE`, not revoked and not ended at `now` (Unix ms). */
export function opensReleaseFlow(
  grant: {
    readonly person_id: string;
    readonly repo: string;
    readonly base: string;
    readonly release: boolean;
    readonly until: string | null;
    readonly revoked_at: string | null;
  },
  person: string,
  now: number,
): boolean {
  return (
    grant.person_id === person &&
    grant.repo.toLowerCase() === RELEASE_REPO &&
    grant.base === RELEASE_BASE &&
    grant.release &&
    grant.revoked_at === null &&
    (grant.until === null || Date.parse(grant.until) > now)
  );
}

/** The address of the page of every approval key below a workgroup's pull requests page
 *  (`ui/screens/pulls/ReleaseKeysScreen.tsx`): where "Show all" of the release pages leads. */
export const releaseKeysPath = (org: string, wg: string): string =>
  `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/pulls/release-keys`;

/** The name the hub gives every dedicated approval key (`agent_hub.auth.approval_passkeys.USER_NAME`). */
export const APPROVAL_USER_NAME = 'agent.dfx.swiss deploy approval';
/** The most active dedicated keys of one person (`PER_USER` of the hub, which refuses one more `quota_exceeded`). */
export const MAX_KEYS = 20;
/** The most keys a page loads that shows more than the keys (06-web.md section 12.3c, C3). */
export const KEYS_PREVIEW = 10;
/** The most keys of one page of the hub (`PAGE_MAX`). */
const KEYS_PAGE = 100;
const CHALLENGE_BYTES = 32;
const USER_HANDLE_BYTES = 16;
const TRANSPORTS = ['usb', 'nfc', 'ble', 'smart-card', 'hybrid', 'internal'];

/** What a key is: a passkey the person signs in with, or one created only for approvals. */
export type ApprovalKeyKind = 'sign-in' | 'dedicated';

/** One active key the person can approve with. */
export interface ApprovalKey {
  readonly kind: ApprovalKeyKind;
  /** b64u credential ID. */
  readonly credentialId: string;
  /** Unix ms. */
  readonly createdAt: number;
  /** `SHA256:<base64 without padding>` of the OpenSSH key blob. */
  readonly fingerprint: string;
  /** `<principal> namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh.com <blob>`. */
  readonly line: string;
  /** The 65-byte uncompressed P-256 point (what an approval's signature is wrapped with). */
  readonly point: Uint8Array;
}

/** Keys the person can approve with and the RP ID they belong to. */
export interface ApprovalKeys {
  readonly rpId: string;
  /** Sign-in passkeys first (most recently used first), then the dedicated keys; a chosen key before all others. */
  readonly keys: readonly ApprovalKey[];
  /** How many sign-in passkeys the pages read left out because they cannot approve: their key is not ES256. Without a
   *  usable key every page was read, so the number is then that of all of them. */
  readonly signInUnusable: number;
  /** Whether the hub has a further page behind these keys. Nobody knows how many keys follow: only the key itself tells
   *  whether it can approve, and the hub checks those of the page alone. */
  readonly more: boolean;
}

/** One page of the hub's list: its keys and the cursor of the next page (null at the end). */
export interface KeysPage extends Omit<ApprovalKeys, 'more'> {
  readonly nextAfter: string | null;
}

/** Where `create()` should look for the new key: this device, or a security key or phone (hybrid). */
export type KeyPlace = 'this-device' | 'other-device';

function ascii(value: unknown): string {
  const text = F.text(value);
  if (!/^[\x21-\x7e]{1,253}$/.test(text)) fail('header_invalid');
  return text;
}

function count(value: unknown): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) fail('header_invalid');
  return value;
}

/** The body of `GET /v1/me/approval-passkeys` for a page of at most `limit` keys, checked strictly: a malformed body is
 *  `header_invalid`, never a guess. A credential named twice is malformed, also once in each list: a key has exactly
 *  one kind. */
export async function approvalKeysOf(json: unknown, limit = KEYS_PAGE): Promise<KeysPage> {
  const body = F.requireKeys(json, [
    'rp_id',
    'approval_passkeys',
    'sign_in_passkeys',
    'sign_in_unusable',
    'next_after',
  ]);
  const rpId = ascii(body.rp_id);
  const signInUnusable = count(body.sign_in_unusable);
  const nextAfter = body.next_after === null ? null : F.text(body.next_after);
  if (nextAfter !== null && !/^[A-Za-z0-9_-]{1,2048}$/.test(nextAfter)) fail('header_invalid');
  const keys: ApprovalKey[] = [];
  const seen = new Set<string>();
  const lists: readonly (readonly [ApprovalKeyKind, unknown])[] = [
    ['sign-in', body.sign_in_passkeys],
    ['dedicated', body.approval_passkeys],
  ];
  for (const [kind, items] of lists) {
    if (!Array.isArray(items) || keys.length + items.length > limit) fail('header_invalid');
    for (const item of items) {
      const key = F.requireKeys(item, ['credential_id', 'public_key', 'created_at']);
      const credentialId = F.text(key.credential_id);
      const raw = b64uDecode(credentialId);
      if (raw.length === 0 || raw.length > 1023 || seen.has(credentialId)) fail('header_invalid');
      seen.add(credentialId);
      const point = b64uDecode(key.public_key, 65);
      keys.push({
        kind,
        credentialId,
        createdAt: parseTime(key.created_at),
        fingerprint: await fingerprint(skKeyBlob(point, rpId)),
        line: allowedSignersLine(point, rpId),
        point,
      });
    }
  }
  return { rpId, keys, signInUnusable, nextAfter };
}

/** One page of `GET /v1/me/approval-passkeys` (03-api.md section 4.1b). */
async function readPage(request: SignedRequest, limit: number, query: Record<string, string>): Promise<KeysPage> {
  const target = `/v1/me/approval-passkeys?${new URLSearchParams({ limit: String(limit), ...query })}`;
  return approvalKeysOf(await request('GET', target), limit);
}

/** The person's keys in the hub's order, read one page after the other until `limit` of them are found or the list
 *  ends. The hub counts a passkey that cannot approve among the rows of a page, so a page may hold fewer keys than asked
 *  for although more follow; it says how many it left out, which is added up here. A list that names a key or a cursor
 *  twice is malformed. `onRead` gets the number of keys read whenever a further page follows. */
async function collect(
  request: SignedRequest,
  limit: number,
  query: Record<string, string>,
  onRead?: (read: number) => void,
): Promise<ApprovalKeys> {
  const keys: ApprovalKey[] = [];
  const passed = new Set<string>();
  let after: Record<string, string> = {};
  let signInUnusable = 0;
  for (;;) {
    const page = await readPage(request, Math.min(KEYS_PAGE, limit - keys.length), { ...query, ...after });
    keys.push(...page.keys);
    signInUnusable += page.signInUnusable;
    const next = page.nextAfter;
    if (next === null || keys.length >= limit) {
      if (new Set(keys.map((key) => key.credentialId)).size !== keys.length) fail('header_invalid');
      return { rpId: page.rpId, keys, signInUnusable, more: next !== null };
    }
    if (passed.has(next)) fail('header_invalid');
    passed.add(next);
    after = { after: next };
    onRead?.(keys.length);
  }
}

/** The first `limit` keys (ten), before them the key `first` (b64u credential ID) while it is an active key of the
 *  person; the hub ignores any other. */
export async function loadApprovalKeys(
  request: SignedRequest,
  first: string | null = null,
  limit = KEYS_PREVIEW,
): Promise<ApprovalKeys> {
  const found = await collect(request, limit, first === null ? {} : { first });
  // the hub answers two lists: a chosen dedicated key stands before the sign-in passkeys as well
  const front = found.keys.filter((key) => key.credentialId === first);
  return { ...found, keys: [...front, ...found.keys.filter((key) => key.credentialId !== first)] };
}

/** Every key of the person, for the full list. While a further page follows, `onRead` gets the number of keys read so
 *  far, which the list says (06-web.md section 12.4). */
export const loadEveryKey = (request: SignedRequest, onRead?: (read: number) => void): Promise<ApprovalKeys> =>
  collect(request, Number.POSITIVE_INFINITY, {}, onRead);

function descriptor(value: unknown): PublicKeyCredentialDescriptor {
  if (!isPlainObject(value)) fail('header_invalid');
  const extra = Object.keys(value).filter((key) => !['type', 'id', 'transports'].includes(key));
  if (extra.length > 0 || value.type !== 'public-key') fail('header_invalid');
  const id = b64uDecode(value.id);
  if (id.length === 0 || id.length > 1023) fail('header_invalid');
  if (value.transports === undefined) return { type: 'public-key', id };
  const transports = value.transports;
  if (!Array.isArray(transports) || !transports.every((name) => TRANSPORTS.includes(name as string))) {
    fail('header_invalid');
  }
  return { type: 'public-key', id, transports: transports as AuthenticatorTransport[] };
}

/**
 * The creation options of a dedicated key from `options` of `POST /v1/me/approval-passkeys/register/begin`
 * (`agent_hub.auth.approval_passkeys.creation_options`), for the RP ID `rpId` of this origin. Every value the key's
 * safety rests on is checked and rebuilt, not passed through: ES256 only, user verification and a resident key
 * required, no `extensions` at all, the purpose as the user's name, a 16-byte user handle.
 */
export function approvalCreationOptions(json: unknown, rpId: string): PublicKeyCredentialCreationOptions {
  if (!isPlainObject(json)) fail('header_invalid');
  const known = ['rp', 'user', 'challenge', 'pubKeyCredParams', 'authenticatorSelection', 'timeout'];
  const optional = ['attestation', 'excludeCredentials'];
  const keys = Object.keys(json);
  if (
    !known.every((key) => keys.includes(key)) ||
    !keys.every((key) => known.includes(key) || optional.includes(key))
  ) {
    // an `extensions` member (PRF or any other) is refused here: a dedicated key has none
    fail('header_invalid');
  }
  const rp = F.requireKeys(json.rp, ['id', 'name']);
  F.literal(rp.id, rpId);
  const user = F.requireKeys(json.user, ['id', 'name', 'displayName']);
  F.literal(user.name, APPROVAL_USER_NAME);
  F.literal(user.displayName, APPROVAL_USER_NAME);
  const handle = b64uDecode(user.id, USER_HANDLE_BYTES);
  const params = json.pubKeyCredParams;
  if (!Array.isArray(params) || params.length !== 1) fail('header_invalid');
  const param = F.requireKeys(params[0], ['type', 'alg']);
  F.literal(param.type, 'public-key');
  F.literal(param.alg, ES256);
  const selection = json.authenticatorSelection;
  if (!isPlainObject(selection)) fail('header_invalid');
  if (!Object.keys(selection).every((key) => ['residentKey', 'userVerification', 'requireResidentKey'].includes(key))) {
    fail('header_invalid');
  }
  F.literal(selection.residentKey, 'required');
  F.literal(selection.userVerification, 'required');
  if (selection.requireResidentKey !== undefined && selection.requireResidentKey !== true) fail('header_invalid');
  F.literal(json.timeout, TIMEOUT_MS);
  if (json.attestation !== undefined) F.literal(json.attestation, 'none');
  const exclude = json.excludeCredentials ?? [];
  if (!Array.isArray(exclude) || exclude.length > MAX_KEYS) fail('header_invalid');
  return {
    rp: { id: rpId, name: F.text(rp.name) },
    user: { id: handle, name: APPROVAL_USER_NAME, displayName: APPROVAL_USER_NAME },
    challenge: b64uDecode(json.challenge, CHALLENGE_BYTES),
    pubKeyCredParams: [{ type: 'public-key', alg: ES256 }],
    authenticatorSelection: { residentKey: 'required', requireResidentKey: true, userVerification: 'required' },
    timeout: TIMEOUT_MS,
    attestation: 'none',
    excludeCredentials: exclude.map(descriptor),
  };
}

/** The options for `place`: "another device" asks for a roaming authenticator (security key, or a phone by QR code). */
export function keyPlaceOptions(
  options: PublicKeyCredentialCreationOptions,
  place: KeyPlace,
): PublicKeyCredentialCreationOptions {
  if (place === 'this-device') return options;
  return {
    ...options,
    authenticatorSelection: { ...options.authenticatorSelection, authenticatorAttachment: 'cross-platform' },
    hints: ['security-key', 'hybrid'],
  } as PublicKeyCredentialCreationOptions;
}

/**
 * Enrolls one dedicated key: the confirmation with one of the person's sign-in passkeys (`signIn`, their b64u IDs),
 * `register/begin`, the person's `create()` gesture with user verification on the authenticator at `place`, and
 * `register/finish`; returns the new key's b64u credential ID. A cancelled gesture rejects with `CeremonyCancelled`;
 * an authenticator that already holds a dedicated key of the person rejects with the browser's `InvalidStateError`.
 */
export async function enrollApprovalKey(
  request: SignedRequest,
  credentials: Credentials,
  rpId: string,
  place: KeyPlace,
  signIn: readonly string[] = [],
): Promise<string> {
  const assertion = await freshAssertion(request, credentials, signIn);
  const begun = await request('POST', '/v1/me/approval-passkeys/register/begin', { body: { assertion } });
  if (!isPlainObject(begun) || Object.keys(begun).length !== 2 || typeof begun.ceremony_id !== 'string') {
    fail('header_invalid');
  }
  F.uuid(begun.ceremony_id);
  const options = approvalCreationOptions(begun.options, rpId);
  const attestation = await createCredential(credentials, keyPlaceOptions(options, place));
  const credential = attestationJson(attestation);
  const finished = await request('POST', '/v1/me/approval-passkeys/register/finish', {
    body: { ceremony_id: begun.ceremony_id, credential },
  });
  if (!isPlainObject(finished) || finished.credential_id !== credential.id) fail('header_invalid');
  return credential.id;
}
