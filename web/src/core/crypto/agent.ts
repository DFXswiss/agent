// Delegated agent access (11-agent-access.md section 3, ADR-056), twin of `agent_hub.crypto.agent`.
//
// - `fingerprint`: `b64u(SHA-256(P || "agent-key\0" || kem_pub || sig_pub)[:16])`, carried in the fragment of the
//   pairing link; the browser compares it with the keys the hub returns.
// - `popText`/`verifyPop`: the agent's proof of possession (the browser never signs one; the vectors name it).
// - The handover secret `r` (32 bytes, drawn by the confirming browser, handed to the agent only over the loopback)
//   yields the bundle key `k` and the claim; the hub stores only `claimHash(claim)`.
// - `sealIdentity`/`openIdentity`: the identity bundle plaintext (04-crypto.md section 4.1) first under `k`
//   (`nonce || AES-GCM(k, plaintext, AAD = info)`), then HPKE-sealed to the agent's X25519 key with the same `info`.
// - `sealLabel`/`openLabel`: `{"host","name"}` (body JSON) HPKE-sealed to the user's identity X25519 key; each text
//   1–64 characters, no leading or trailing space, none of the Unicode categories Cc Cf Zl Zp Cs Co Cn.
//
// Pairing from another computer (ADR-067, 11-agent-access.md sections 3 and 5.4):
// - `agentCode`: `crockford32(SHA-256(P || "agent-code\0" || canonical({"fp","mode":"remote","nonce","origin",
//   "pairing_id"})))[:10]` with the hub's 16-byte nonce; the user types it, the page never shows it.
// - `sealHandover`/`openHandover`: `canonical({"k","r"})` (platform root key of the build, `r`) HPKE-sealed to the
//   agent's X25519 key with `info = P || "agent-handover\0" || ids`; the hub only relays it.
// - `returnCode`: `crockford32(HKDF(r, P || "agent-return\0" || ids))[:8]`, shown by the page after the
//   confirmation; the agent accepts the handover only when the user gives it this code.
// - `parseCode`: the typed form of a code (lower case, spaces and dashes; `I`/`L` read as `1`, `O` as `0`);
//   `formatCode` shows it in two groups.
//
// An account of an agent alone (rule E-27, KOR-62, 11-agent-access.md sections 3 and 5.5): the agent tool creates the
// user's identity itself, with no passkey, and proves possession with signatures; the proof names its method
// (`PROOF_METHODS`, today only `agent-signature-v1`; `checkProofMethod`).
// - `accountText`: `P || "agent-account\0" || canonical({"agent","agent_pub":{kem,sig},"invite_id","method",
//   "pub":{kem,sig},"user"})`, signed by `sk_inv`, the new identity and the new agent key (`verifyText`).
// - `recoverText`: `P || "agent-recover\0" || canonical({"agent","agent_pub":{kem,sig},"challenge","method","user"})`
//   with the 32-byte challenge of `recovery/begin`, signed by the recovered identity and the new agent key.
//
// The agent's own identity (ADR-082 sections 1, 2 and 9.1): the agent never receives the user's identity.
// - `certText`: the delegation certificate `P || "agent-cert\0" || canonical({"agent","gen","pub":{kem,sig},"user",
//   "v"})`, signed once by the user's identity (`signCert`); every verifier checks it under the user's signing key
//   from its verified log (`verifyCert`, `certVersion`). `gen` >= 1 is the generation the hub counts per user. `v` is
//   2 (`CERT_VERSION`, ADR-432) for every certificate issued now, valid in a log only where its agent is added
//   `alongside`; `v: 1` (`CERT_VERSION_REPLACING`, ADR-082) stays valid in both forms of the entry. `v: 3`
//   (`CERT_VERSION_ACCESS`, ADR-4880) also names the kind of access, `"access": "full"|"session"` (`certAccess`); an
//   older certificate names none and proves none. `v: 4` (`CERT_VERSION_CHAINED`, ADR-5003) is signed by an agent with
//   full access, named as `"via"`, for an agent it confirms; it counts only with the chain of certificates from the one
//   the user signed to `via` (`chainedAccess`), and ends with any agent of it.
// - `sealUser`/`openUser`: the agent's anchor, the user's public keys and the certificate, sealed like the identity
//   (`k` from `r`, AES-GCM inner with AAD = info, HPKE outer) with `info = P || "agent-user\0" || ids` and the
//   plaintext `canonical({"cert","kem","sig"})` (exact keys, canonical, else `header_invalid`).
// - `orchestratorKeyText`: `P || "orchestrator-key\0" || canonical({"fp","pairing_id","session"})`, signed by the
//   device that executes an orchestrator session over the fingerprint of the keys the session drew (ADR-082 §6.2).
// - `orchestratorHandoverText`: `P || "orchestrator-handover\0" || canonical({"ct","pairing","session"})`, signed by
//   the task owner's identity over the handover sealed to that session (`signText`, ADR-082 §9.8).
// - `actText`: `P || "agent-act\0" || canonical({"act","agent","challenge","content","expires","person","target",
//   "v"})`, signed by an agent with full access where its person makes a gesture (ADR-4880).
// - `freshText`/`signFresh`/`requireFresh`: the renewal, `P || "agent-fresh\0" || canonical({"access":"full","agent",
//   "fresh_until","gen","issued_at","sig","user","v"})`, signed by the user's identity without a question while its agent
//   is active (job "agents"): this agent still has full access until `fresh_until`, at most `FRESH_MS` later. Whoever
//   checks an act without trusting the hub asks for it, because only the hub would tell it of a revocation.
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, equalBytes } from '../encoding/bytes';
import { bodyJson, canonical, parseJson } from '../encoding/json';
import { formatTime, parseTime } from '../encoding/time';
import * as aead from './aead';
import { bundlePlaintext, parseBundlePlaintext } from './bundle';
import { CryptoError, type ErrorCode, fail } from './errors';
import { b64uBytes, requireInt, requireKeys, time, uuid } from './fields';
import * as hpke from './hpke';
import { hkdf, hkdfAesKey } from './kdf';
import {
  ED25519_SIGNATURE_BYTES,
  ed25519Sign,
  ed25519VerifyB64u,
  type Identity,
  type KeyPair,
  RAW_KEY_BYTES,
} from './keys';
import * as L from './labels';
import { Secret } from './secret';
import { sha256 } from './subtle';

export const FINGERPRINT_BYTES = 16;
export const SECRET_BYTES = 32;
export const LABEL_TEXT_MAX = 64;
/** Longest personal message of a request for access (rule E-28, KOR-64), in characters. */
export const MESSAGE_TEXT_MAX = 500;
export const MODE_REMOTE = 'remote';
export const NONCE_BYTES = 16;
export const AGENT_CODE_LENGTH = 10;
export const RETURN_CODE_LENGTH = 8;
export const METHOD_AGENT_SIGNATURE = 'agent-signature-v1';
export const PROOF_METHODS: readonly string[] = [METHOD_AGENT_SIGNATURE];
export const CHALLENGE_BYTES = 32;
export const CROCKFORD32 = '0123456789ABCDEFGHJKMNPQRSTVWXYZ';
const CODE_ALIASES: Readonly<Record<string, string>> = { I: '1', L: '1', O: '0' };
const HANDOVER_KEYS = ['k', 'r'];
const LABEL_KEYS = ['host', 'name'];
// Controls, format characters (bidi overrides, zero-width), line/paragraph separators, surrogates, private use and
// unassigned code points.
const REFUSED = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}\p{Co}\p{Cn}]/u;

/** The label an agent gives itself: its name and the computer's name (as the agent states them). */
export interface AgentLabel {
  readonly host: string;
  readonly name: string;
}

type Raw = Uint8Array | Secret;

function requireRaw(raw: Uint8Array, length: number): Uint8Array {
  if (raw.length !== length) fail('header_invalid');
  return raw;
}

function secretOf(secret: Raw): Secret {
  if (secret.length !== SECRET_BYTES) fail('header_invalid');
  return secret instanceof Secret ? secret : Secret.of(secret);
}

/** The 22-character fingerprint of an agent's public keys. */
export async function fingerprint(kemPub: Uint8Array, sigPub: Uint8Array): Promise<string> {
  const keys = concat(requireRaw(kemPub, RAW_KEY_BYTES), requireRaw(sigPub, RAW_KEY_BYTES));
  const digest = await sha256(concat(L.label(L.LABEL_AGENT_KEY), keys));
  return b64uEncode(digest.subarray(0, FINGERPRINT_BYTES));
}

/** The text of the agent's proof of possession. */
export function popText(pairingId: string, kemPub: Uint8Array, sigPub: Uint8Array): Uint8Array<ArrayBuffer> {
  const fields = {
    kem: b64uEncode(requireRaw(kemPub, RAW_KEY_BYTES)),
    pairing_id: pairingId,
    sig: b64uEncode(requireRaw(sigPub, RAW_KEY_BYTES)),
  };
  return concat(L.label(L.LABEL_AGENT_PAIR), canonical(fields));
}

/** `signature_invalid` unless `pop` is the signature of `sigPub` over `popText`. */
export function verifyPop(pairingId: string, kemPub: Uint8Array, sigPub: Uint8Array, pop: unknown): Promise<void> {
  return ed25519VerifyB64u(sigPub, pop, popText(pairingId, kemPub, sigPub));
}

const ids = (agentId: string, userId: string) => canonical({ agent: agentId, user: userId });

/** The HPKE `info` (and inner AAD) of the identity sealed to the agent. */
export function identityInfo(agentId: string, userId: string): Uint8Array<ArrayBuffer> {
  return concat(L.label(L.LABEL_AGENT_BUNDLE), ids(agentId, userId));
}

/** The HPKE `info` of the label sealed to the user. */
export function labelInfo(agentId: string, userId: string): Uint8Array<ArrayBuffer> {
  return concat(L.label(L.LABEL_AGENT_LABEL), ids(agentId, userId));
}

/** `k = HKDF(r, P || "agent-bundle-key\0" || ids)` as a non-extractable AES-256-GCM key. */
export function bundleKey(secret: Raw, agentId: string, userId: string): Promise<CryptoKey> {
  return hkdfAesKey(secretOf(secret), concat(L.label(L.LABEL_AGENT_BUNDLE_KEY), ids(agentId, userId)));
}

/** The claim the agent sends: `HKDF(r, P || "agent-claim\0" || ids)`. */
export function claim(secret: Raw, agentId: string, userId: string): Promise<Uint8Array<ArrayBuffer>> {
  return hkdf(secretOf(secret), concat(L.label(L.LABEL_AGENT_CLAIM), ids(agentId, userId)));
}

/** `SHA-256(P || "agent-claim-hash\0" || claim)` of a 32-byte claim (what the hub stores). */
export function claimHash(claimRaw: Uint8Array): Promise<Uint8Array<ArrayBuffer>> {
  return sha256(concat(L.label(L.LABEL_AGENT_CLAIM_HASH), requireRaw(claimRaw, SECRET_BYTES)));
}

/** Fixed values of a seal (test vectors only). */
export interface Fixed {
  readonly nonce?: Uint8Array;
  readonly ephemeral?: Uint8Array;
}

/** The user's identity under `k` and sealed to the agent's X25519 key (b64u). */
export async function sealIdentity(
  agentKemPub: Uint8Array,
  secret: Raw,
  agentId: string,
  userId: string,
  identity: Identity,
  fixed: Fixed = {},
): Promise<string> {
  const info = identityInfo(agentId, userId);
  const key = await bundleKey(secret, agentId, userId);
  const inner = await aead.sealBlob(key, bundlePlaintext(identity), info, fixed.nonce);
  return b64uEncode(await hpke.seal(agentKemPub, info, inner, fixed.ephemeral));
}

/** The inverse of `sealIdentity` (`hpke_short`, `decrypt_failed`, `header_invalid`). */
export async function openIdentity(
  agentKem: KeyPair,
  secret: Raw,
  agentId: string,
  userId: string,
  sealed: string,
): Promise<Identity> {
  const info = identityInfo(agentId, userId);
  const inner = await hpke.open(agentKem, info, b64uDecode(sealed));
  return parseBundlePlaintext(await aead.openBlob(await bundleKey(secret, agentId, userId), inner, info));
}

function isRuledText(text: unknown, max: number): text is string {
  return (
    typeof text === 'string' &&
    [...text].length >= 1 &&
    [...text].length <= max &&
    text === text.trim() &&
    !REFUSED.test(text)
  );
}

/** Whether `text` may be the name or host of a label (module comment). */
export function isLabelText(text: unknown): text is string {
  return isRuledText(text, LABEL_TEXT_MAX);
}

/**
 * Whether `text` may be the personal message of a request for access (rule E-28, KOR-64): 1–500 characters under the
 * label rules. It is shown only as plain text, quoted as the requester's words.
 */
export function isMessageText(text: unknown): text is string {
  return isRuledText(text, MESSAGE_TEXT_MAX);
}

/** Exactly `{"host","name"}` with valid texts (`header_invalid`). */
export function checkLabel(value: unknown): AgentLabel {
  const label = requireKeys(value, LABEL_KEYS);
  if (!LABEL_KEYS.every((key) => isLabelText(label[key]))) fail('header_invalid');
  return { host: label.host as string, name: label.name as string };
}

/** The label sealed to the user's identity X25519 key (b64u). */
export async function sealLabel(
  userKemPub: Uint8Array,
  agentId: string,
  userId: string,
  label: unknown,
  ephemeral?: Uint8Array,
): Promise<string> {
  const body = bodyJson(checkLabel(label));
  return b64uEncode(await hpke.seal(userKemPub, labelInfo(agentId, userId), body, ephemeral));
}

/** The inverse of `sealLabel`; the plaintext must be the exact body JSON of a valid label. */
export async function openLabel(
  userKem: KeyPair,
  agentId: string,
  userId: string,
  sealed: string,
): Promise<AgentLabel> {
  const plaintext = await hpke.open(userKem, labelInfo(agentId, userId), b64uDecode(sealed));
  const label = checkLabel(parseJson(plaintext));
  if (!equalBytes(bodyJson(label), plaintext)) fail('header_invalid');
  return label;
}

/** Crockford base32 of `raw` (big-endian bits, 5 per character, the last one padded with zeros). */
export function crockford32(raw: Uint8Array): string {
  const bits = [...raw].map((byte) => byte.toString(2).padStart(8, '0')).join('');
  let text = '';
  for (let at = 0; at < bits.length; at += 5) text += CROCKFORD32[parseInt(bits.slice(at, at + 5).padEnd(5, '0'), 2)];
  return text;
}

/** The SHA-256 input of the agent code. */
export function codeInput(pairingId: string, fp: string, nonce: Uint8Array, origin: string): Uint8Array<ArrayBuffer> {
  const fields = {
    fp,
    mode: MODE_REMOTE,
    nonce: b64uEncode(requireRaw(nonce, NONCE_BYTES)),
    origin,
    pairing_id: pairingId,
  };
  return concat(L.label(L.LABEL_AGENT_CODE), canonical(fields));
}

/** The 10-character agent code of a remote pairing (the user types it on the page). */
export async function agentCode(pairingId: string, fp: string, nonce: Uint8Array, origin: string): Promise<string> {
  return crockford32(await sha256(codeInput(pairingId, fp, nonce, origin))).slice(0, AGENT_CODE_LENGTH);
}

/** The HKDF `info` of the return code. */
export function returnInfo(agentId: string, userId: string): Uint8Array<ArrayBuffer> {
  return concat(L.label(L.LABEL_AGENT_RETURN), ids(agentId, userId));
}

/** The 8-character return code the page shows after the confirmation. */
export async function returnCode(secret: Raw, agentId: string, userId: string): Promise<string> {
  return crockford32(await hkdf(secretOf(secret), returnInfo(agentId, userId))).slice(0, RETURN_CODE_LENGTH);
}

/** The canonical code of a typed text (module comment); exactly `length` characters, else `header_invalid`. */
export function parseCode(text: unknown, length: number): string {
  if (typeof text !== 'string') fail('header_invalid');
  const code = [...text.toUpperCase().replaceAll(' ', '').replaceAll('-', '')]
    .map((char) => CODE_ALIASES[char] ?? char)
    .join('');
  if (code.length !== length || [...code].some((char) => !CROCKFORD32.includes(char))) fail('header_invalid');
  return code;
}

/** The typed code, or null when it is not a well-formed code of `length` characters. */
export function tryParseCode(text: string, length: number): string | null {
  try {
    return parseCode(text, length);
  } catch {
    return null;
  }
}

/** Two groups separated by a dash (`XXXXX-XXXXX`, `XXXX-XXXX`). */
export function formatCode(code: string): string {
  const half = Math.floor(code.length / 2);
  return `${code.slice(0, half)}-${code.slice(half)}`;
}

/** The HPKE `info` of the handover sealed to the agent. */
export function handoverInfo(agentId: string, userId: string): Uint8Array<ArrayBuffer> {
  return concat(L.label(L.LABEL_AGENT_HANDOVER), ids(agentId, userId));
}

/** `canonical({"k","r"})`: the plaintext of `handover_ct`. */
export function handoverPlaintext(secret: Raw, rootKey: string): Uint8Array<ArrayBuffer> {
  const r = secretOf(secret).reveal((raw) => b64uEncode(raw));
  return canonical({ k: b64uEncode(b64uDecode(rootKey, RAW_KEY_BYTES)), r });
}

/** `handover_ct`: `r` and the platform root key sealed to the agent (`ephemeral` only for test vectors). */
export async function sealHandover(
  agentKemPub: Uint8Array,
  agentId: string,
  userId: string,
  secret: Raw,
  rootKey: string,
  ephemeral?: Uint8Array,
): Promise<string> {
  const plaintext = handoverPlaintext(secret, rootKey);
  return b64uEncode(await hpke.seal(agentKemPub, handoverInfo(agentId, userId), plaintext, ephemeral));
}

/** The inverse of `sealHandover`: `r` and the platform root key; the plaintext must be exactly canonical. */
export async function openHandover(
  agentKem: KeyPair,
  agentId: string,
  userId: string,
  sealed: string,
): Promise<{ readonly secret: Uint8Array<ArrayBuffer>; readonly rootKey: string }> {
  const plaintext = await hpke.open(agentKem, handoverInfo(agentId, userId), b64uDecode(sealed));
  const value = requireKeys(parseJson(plaintext), HANDOVER_KEYS);
  const secret = b64uDecode(value.r, SECRET_BYTES);
  const rootKey = value.k as string;
  if (!equalBytes(handoverPlaintext(secret, rootKey), plaintext)) fail('header_invalid');
  return { secret, rootKey };
}

/** The fields of `accountText` (raw 32-byte public keys). */
export interface AccountFields {
  readonly agentId: string;
  readonly agentKem: Uint8Array;
  readonly agentSig: Uint8Array;
  readonly inviteId: string;
  readonly method: unknown;
  readonly userId: string;
  readonly userKem: Uint8Array;
  readonly userSig: Uint8Array;
}

/** The fields of `recoverText` (raw 32-byte public keys and challenge). */
export interface RecoverFields {
  readonly agentId: string;
  readonly agentKem: Uint8Array;
  readonly agentSig: Uint8Array;
  readonly challenge: Uint8Array;
  readonly method: unknown;
  readonly userId: string;
}

const publicKeys = (kemPub: Uint8Array, sigPub: Uint8Array) => ({
  kem: b64uEncode(requireRaw(kemPub, RAW_KEY_BYTES)),
  sig: b64uEncode(requireRaw(sigPub, RAW_KEY_BYTES)),
});

/** A proof method of `PROOF_METHODS` (`header_invalid` otherwise). */
export function checkProofMethod(method: unknown): string {
  if (!(PROOF_METHODS as readonly unknown[]).includes(method)) fail('header_invalid');
  return method as string;
}

/** The text the invitation key, the new identity and the new agent key sign for an account of an agent alone. */
export function accountText(f: AccountFields): Uint8Array<ArrayBuffer> {
  const fields = {
    agent: f.agentId,
    agent_pub: publicKeys(f.agentKem, f.agentSig),
    invite_id: f.inviteId,
    method: checkProofMethod(f.method),
    pub: publicKeys(f.userKem, f.userSig),
    user: f.userId,
  };
  return concat(L.label(L.LABEL_AGENT_ACCOUNT), canonical(fields));
}

/** The text the recovered identity and the new agent key sign to make the new agent the main orchestrator. */
export function recoverText(f: RecoverFields): Uint8Array<ArrayBuffer> {
  const fields = {
    agent: f.agentId,
    agent_pub: publicKeys(f.agentKem, f.agentSig),
    challenge: b64uEncode(requireRaw(f.challenge, CHALLENGE_BYTES)),
    method: checkProofMethod(f.method),
    user: f.userId,
  };
  return concat(L.label(L.LABEL_AGENT_RECOVER), canonical(fields));
}

/** `signature_invalid` unless `signature` (b64u) is the signature of `sigPub` over `text`. */
export function verifyText(sigPub: Uint8Array, signature: unknown, text: Uint8Array): Promise<void> {
  return ed25519VerifyB64u(sigPub, signature, text);
}

/** The version inside the text of every certificate issued now (ADR-432): in a membership log only valid where its
 *  agent is added `alongside`. */
export const CERT_VERSION = 2;
/** The form of ADR-082, still verified (in a log in either form of the entry). */
export const CERT_VERSION_REPLACING = 1;
/** Every known certificate version, the current one first. */
export const CERT_VERSIONS: readonly number[] = [CERT_VERSION, CERT_VERSION_REPLACING];
/** The form that also names the kind of access the user gives the agent (ADR-4880). */
export const CERT_VERSION_ACCESS = 3;
/** The kinds of access: `full` (the agent may do everything its user may) and `session` (an agent made from a session
 *  keeps the limits of a session). */
export const ACCESS = ['full', 'session'] as const;
export type AgentAccess = (typeof ACCESS)[number];
/** The form an agent with full access signs for an agent it confirms itself (ADR-5003, module comment). */
export const CERT_VERSION_CHAINED = 4;
/** The most agents between the user and a new agent (`checkChain`). */
export const MAX_CHAIN = 8;
const CHAIN_KEYS = ['cert', 'gen', 'id', 'pub'];
const CERT_BYTES = 64;
/** The highest certificate generation. */
export const MAX_GEN = 2 ** 31 - 1;
const PUB_KEYS = ['kem', 'sig'];
const USER_KEYS = ['cert', 'kem', 'sig'];

/** Public keys as b64u texts (`{kem, sig}` of a log entry). */
export interface PublicKeys {
  readonly kem: string;
  readonly sig: string;
}

/** Exactly `{kem, sig}`, each the b64u text of a 32-byte key (`header_invalid` otherwise). */
export function publicKeysOf(pub: unknown): PublicKeys {
  const value = requireKeys(pub, PUB_KEYS);
  return { kem: b64uBytes(value.kem, RAW_KEY_BYTES), sig: b64uBytes(value.sig, RAW_KEY_BYTES) };
}

/** What a delegation certificate binds: the agent, its keys, its user and its generation. */
export interface CertFields {
  readonly agent: string;
  readonly pub: unknown;
  readonly user: string;
  readonly gen: unknown;
}

/** The text the user's identity signs to make `pub` the keys of its agent, in the form `version` (`header_invalid` if
 *  malformed or of an unknown version). `access` is the kind `CERT_VERSION_ACCESS` and `CERT_VERSION_CHAINED` name:
 *  required there, refused in every other version (`header_invalid`); so is `via`, the agent that signs
 *  `CERT_VERSION_CHAINED`. */
export function certText(
  f: CertFields,
  version: number = CERT_VERSION,
  access: string | null = null,
  via: string | null = null,
): Uint8Array<ArrayBuffer> {
  const known =
    version === CERT_VERSION_ACCESS || version === CERT_VERSION_CHAINED
      ? (ACCESS as readonly (string | null)[]).includes(access)
      : CERT_VERSIONS.includes(version) && access === null;
  if (!known || (via !== null) !== (version === CERT_VERSION_CHAINED)) fail('header_invalid');
  const fields = {
    ...(access === null ? {} : { access }),
    agent: uuid(f.agent),
    gen: requireInt(f.gen, 1, MAX_GEN),
    pub: publicKeysOf(f.pub),
    user: uuid(f.user),
    v: version,
    ...(via === null ? {} : { via: uuid(via) }),
  };
  return concat(L.label(L.LABEL_AGENT_CERT), canonical(fields));
}

/** The certificate (b64u Ed25519 signature) by the user's signing key, in the current form unless `version`. */
export async function signCert(
  userSig: CryptoKey,
  f: CertFields,
  version: number = CERT_VERSION,
  access: string | null = null,
): Promise<string> {
  return b64uEncode(await ed25519Sign(userSig, certText(f, version, access)));
}

/** The kind of access a certificate text names (`certText`): what a client shows its user before the signature is read
 *  from exactly the bytes it signs, never from an answer of the hub (ADR-4880); null for a form that names none. */
export function certTextAccess(text: Uint8Array): AgentAccess | null {
  const label = L.label(L.LABEL_AGENT_CERT);
  if (!equalBytes(text.subarray(0, label.length), label)) fail('header_invalid');
  const fields = parseJson(text.subarray(label.length)) as Record<string, unknown>;
  if (fields.v !== CERT_VERSION_ACCESS) return null;
  return ACCESS.find((kind) => kind === fields.access) ?? fail('header_invalid');
}

/** The kind of access `cert` proves: the kind the user signed (`CERT_VERSION_ACCESS`), null for the user's signature
 *  over an older form, which names none; `signature_invalid` for neither, `header_invalid` for malformed fields or a
 *  malformed signature. */
export async function certAccess(userSigPub: Uint8Array, cert: unknown, f: CertFields): Promise<AgentAccess | null> {
  for (const access of ACCESS) if (await certNames(userSigPub, cert, f, access)) return access;
  await verifyCert(userSigPub, cert, f);
  return null;
}

/** Whether `cert` is the user's signature over the certificate of exactly this kind of access. */
export async function certNames(
  userSigPub: Uint8Array,
  cert: unknown,
  f: CertFields,
  access: string,
): Promise<boolean> {
  return signedBy(userSigPub, cert, certText(f, CERT_VERSION_ACCESS, access));
}

async function signedBy(sigPub: Uint8Array, cert: unknown, text: Uint8Array): Promise<boolean> {
  try {
    await ed25519VerifyB64u(sigPub, cert, text);
  } catch (error) {
    if (error instanceof CryptoError) return false;
    throw error;
  }
  return true;
}

/** One agent of a chain (`checkChain`), as a log entry carries it. */
export interface ChainLink {
  readonly cert: string;
  readonly gen: number;
  readonly id: string;
  readonly pub: PublicKeys;
}

/** The chain of a certificate of `CERT_VERSION_CHAINED`: 1 to `MAX_CHAIN` agents `{cert, gen, id, pub}`, the one the
 *  user confirmed first, the one that signed the certificate last, each once (`header_invalid` otherwise). */
export function checkChain(chain: unknown): readonly ChainLink[] {
  if (!Array.isArray(chain) || chain.length < 1 || chain.length > MAX_CHAIN) fail('header_invalid');
  const ids = new Set<string>();
  for (const item of chain) {
    const link = requireKeys(item, CHAIN_KEYS);
    ids.add(uuid(link.id));
    publicKeysOf(link.pub);
    requireInt(link.gen, 1, MAX_GEN);
    b64uBytes(link.cert, CERT_BYTES);
  }
  if (ids.size !== chain.length) fail('header_invalid');
  return chain as ChainLink[];
}

/** `certAccess` of an agent another agent confirmed (`chain`; null: the user signed `cert` itself). Every agent of the
 *  chain must hold full access: the first by the user's certificate of that kind - or, `stated`, by what the caller
 *  knows from the user's own `agent_access` beside an older certificate -, each further one by the signature of the one
 *  before it. `signature_invalid` for everything else, `header_invalid` for a malformed chain. The chain says who gave
 *  the access, not that they still may: the caller refuses an agent once one of its chain is revoked
 *  (`revokedAgents`). */
export async function chainedAccess(
  userSigPub: Uint8Array,
  cert: unknown,
  chain: unknown,
  f: CertFields,
  stated = false,
): Promise<AgentAccess | null> {
  if (chain === null) return certAccess(userSigPub, cert, f);
  const links = checkChain(chain);
  if (links.some((link) => link.id === f.agent)) fail('header_invalid');
  const fieldsOf = (link: ChainLink) => ({ agent: link.id, pub: link.pub, user: f.user, gen: link.gen });
  const first = links[0]!;
  const root = await certAccess(userSigPub, first.cert, fieldsOf(first));
  if (root !== 'full' && !(root === null && stated)) fail('signature_invalid');
  let signer = first;
  for (const link of links.slice(1)) {
    const text = certText(fieldsOf(link), CERT_VERSION_CHAINED, 'full', signer.id);
    await ed25519VerifyB64u(b64uDecode(signer.pub.sig), link.cert, text);
    signer = link;
  }
  for (const access of ACCESS) {
    const text = certText(f, CERT_VERSION_CHAINED, access, signer.id);
    if (await signedBy(b64uDecode(signer.pub.sig), cert, text)) return access;
  }
  return fail('signature_invalid');
}

/** The first of `versions` under whose `certText` `cert` is the user's signature (`userSigPub`, raw);
 *  `signature_invalid` for none, `header_invalid` for malformed fields or a malformed signature. */
export async function certVersion(
  userSigPub: Uint8Array,
  cert: unknown,
  f: CertFields,
  versions: readonly number[] = CERT_VERSIONS,
): Promise<number> {
  const texts = versions.map((version) => [version, certText(f, version)] as const);
  let code: ErrorCode = 'signature_invalid';
  for (const [version, text] of texts) {
    try {
      await ed25519VerifyB64u(userSigPub, cert, text);
      return version;
    } catch (error) {
      code = (error as CryptoError).code; // `ed25519VerifyB64u` refuses only with a `CryptoError`
    }
  }
  return fail(code);
}

/** `signature_invalid` unless `cert` is the user's signature (`userSigPub`, raw) over `certText(f)` of one of
 *  `versions` (by default either form: both name the same agent, keys and generation). */
export async function verifyCert(
  userSigPub: Uint8Array,
  cert: unknown,
  f: CertFields,
  versions: readonly number[] = CERT_VERSIONS,
): Promise<void> {
  await certVersion(userSigPub, cert, f, versions);
}

/** The user anchor the agent receives: the user's public keys and the certificate. */
export interface UserAnchor {
  readonly kem: string;
  readonly sig: string;
  readonly cert: string;
}

/** The HPKE `info` (and inner AAD) of the user anchor sealed to the agent. */
export function userInfo(agentId: string, userId: string): Uint8Array<ArrayBuffer> {
  return concat(L.label(L.LABEL_AGENT_USER), ids(agentId, userId));
}

/** `canonical({"cert","kem","sig"})` of a well-formed anchor (`header_invalid` otherwise). */
export function userPlaintext(anchor: UserAnchor): Uint8Array<ArrayBuffer> {
  const cert = b64uBytes(anchor.cert, ED25519_SIGNATURE_BYTES);
  return canonical({ cert, ...publicKeysOf({ kem: anchor.kem, sig: anchor.sig }) });
}

/** `user_ct`: the user anchor under `k` and sealed to the agent's X25519 key (b64u). */
export async function sealUser(
  agentKemPub: Uint8Array,
  secret: Raw,
  agentId: string,
  userId: string,
  anchor: UserAnchor,
  fixed: Fixed = {},
): Promise<string> {
  const info = userInfo(agentId, userId);
  const key = await bundleKey(secret, agentId, userId);
  const inner = await aead.sealBlob(key, userPlaintext(anchor), info, fixed.nonce);
  return b64uEncode(await hpke.seal(agentKemPub, info, inner, fixed.ephemeral));
}

/** The inverse of `sealUser` (`hpke_short`, `decrypt_failed`, `header_invalid`). */
export async function openUser(
  agentKem: KeyPair,
  secret: Raw,
  agentId: string,
  userId: string,
  sealed: string,
): Promise<UserAnchor> {
  const info = userInfo(agentId, userId);
  const inner = await hpke.open(agentKem, info, b64uDecode(sealed));
  const plaintext = await aead.openBlob(await bundleKey(secret, agentId, userId), inner, info);
  const value = requireKeys(parseJson(plaintext), USER_KEYS);
  const anchor = { kem: value.kem as string, sig: value.sig as string, cert: value.cert as string };
  if (!equalBytes(userPlaintext(anchor), plaintext)) fail('header_invalid');
  return anchor;
}

/** The text the executing device signs over the fingerprint of an orchestrator session's keys. */
export function orchestratorKeyText(fp: unknown, pairingId: unknown, sessionId: unknown): Uint8Array<ArrayBuffer> {
  const fields = { fp: b64uBytes(fp, FINGERPRINT_BYTES), pairing_id: uuid(pairingId), session: uuid(sessionId) };
  return concat(L.label(L.LABEL_ORCHESTRATOR_KEY), canonical(fields));
}

/** The text the task owner signs over the handover sealed to an orchestrator session. */
export function orchestratorHandoverText(ct: unknown, pairingId: unknown, sessionId: unknown): Uint8Array<ArrayBuffer> {
  b64uDecode(ct);
  const fields = { ct: ct as string, pairing: uuid(pairingId), session: uuid(sessionId) };
  return concat(L.label(L.LABEL_ORCHESTRATOR_HANDOVER), canonical(fields));
}

/** The version inside the statement of an act an agent proves with its own key (ADR-4880). */
export const ACT_VERSION = 1;
const CONTENT_BYTES = 32;
const ACT_NAME = /^[a-z][a-z0-9_]{0,63}$/;
const ACT_TARGET = /^[!-~]{1,256}$/;

/** The fields of `actText`; `content` is the SHA-256 of what the act does exactly. */
export interface ActFields {
  readonly act: string;
  readonly agentId: string;
  readonly challenge: Uint8Array;
  readonly content: Uint8Array;
  readonly expires: string;
  readonly person: string;
  readonly target: string;
}

/** The statement an agent with full access signs with its own key where a person makes a gesture. */
export function actText(f: ActFields): Uint8Array<ArrayBuffer> {
  if (!ACT_NAME.test(f.act) || !ACT_TARGET.test(f.target)) fail('header_invalid');
  const fields = {
    act: f.act,
    agent: uuid(f.agentId),
    challenge: b64uEncode(requireRaw(f.challenge, CHALLENGE_BYTES)),
    content: b64uEncode(requireRaw(f.content, CONTENT_BYTES)),
    expires: time(f.expires),
    person: uuid(f.person),
    target: f.target,
    v: ACT_VERSION,
  };
  return concat(L.label(L.LABEL_AGENT_ACT), canonical(fields));
}

/** The version inside the renewal of an agent's full access (ADR-4880). */
export const FRESH_VERSION = 1;
/** The longest time one renewal may hold, from `issued_at` to `fresh_until`. */
export const FRESH_MS = 24 * 3600 * 1000;
/** How far `issued_at` may lie ahead of the verifier's clock. */
export const FRESH_SKEW_MS = 120 * 1000;
const FRESH_KEYS = ['fresh_until', 'issued_at', 'sig'];

/** The agent a renewal is for, as the verifier knows it: never from the hub's word alone. */
export interface FreshFields {
  readonly agentId: string;
  /** The agent's signing key (raw). */
  readonly agentSig: Uint8Array;
  readonly gen: unknown;
  readonly userId: string;
}

/** A renewal as it is sent and stored. */
export interface Renewal {
  readonly fresh_until: string;
  readonly issued_at: string;
  readonly sig: string;
}

/** The text the user's identity signs for its agent with full access (`header_invalid` for a malformed field). */
export function freshText(f: FreshFields, issuedAt: unknown, freshUntil: unknown): Uint8Array<ArrayBuffer> {
  const fields = {
    access: 'full',
    agent: uuid(f.agentId),
    fresh_until: time(freshUntil),
    gen: requireInt(f.gen, 1, MAX_GEN),
    issued_at: time(issuedAt),
    sig: b64uEncode(requireRaw(f.agentSig, RAW_KEY_BYTES)),
    user: uuid(f.userId),
    v: FRESH_VERSION,
  };
  return concat(L.label(L.LABEL_AGENT_FRESH), canonical(fields));
}

/** A renewal from `issuedAt` (Unix ms) for the longest time. */
export async function signFresh(userSig: CryptoKey, f: FreshFields, issuedAt: number): Promise<Renewal> {
  const times = { fresh_until: formatTime(issuedAt + FRESH_MS), issued_at: formatTime(issuedAt) };
  return { ...times, sig: await signText(userSig, freshText(f, times.issued_at, times.fresh_until)) };
}

/** The end (Unix ms) of `renewal`, when the user's identity still gives this agent full access at `now` (Unix ms, the
 *  verifier's own clock). `access_not_fresh` for no renewal, one that ended, one that holds longer than `FRESH_MS` or
 *  one from the future; `signature_invalid` for one of another identity, for another agent or altered;
 *  `header_invalid` for a malformed one. */
export async function requireFresh(
  userSigPub: Uint8Array,
  renewal: unknown,
  f: FreshFields,
  now: number,
): Promise<number> {
  if (renewal === null || renewal === undefined) fail('access_not_fresh');
  const value = requireKeys(renewal, FRESH_KEYS);
  await ed25519VerifyB64u(userSigPub, value.sig, freshText(f, value.issued_at, value.fresh_until));
  const [issued, until] = [parseTime(value.issued_at), parseTime(value.fresh_until)];
  if (issued > now + FRESH_SKEW_MS || until - issued > FRESH_MS || until <= now) fail('access_not_fresh');
  return until;
}

/** The b64u Ed25519 signature of `key` over `text`. */
export async function signText(key: CryptoKey, text: Uint8Array<ArrayBuffer>): Promise<string> {
  return b64uEncode(await ed25519Sign(key, text));
}
