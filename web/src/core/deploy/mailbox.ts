// The sealed mailbox of a deploy target (ADR-849 sections 3.4 and 3.5), the browser twin of `agent_hub.deploy.mailbox`
// and of the receiving device's client of ADR-849's device protocol. An entry is `{"header": {...}, "boxes": {...}}`; each box
// is the HPKE single-shot seal (`crypto/hpke.ts`) of the body JSON to one recipient's X25519 key with
// `info = P || "deploy-entry\0" || <recipient> || "\0" || canonical(header)` and empty AAD.
//
// - `checkEntry`, `openEntry`: what the hub checks (exact key sets, formats, the boxes of the kind), then the reader's box
//   opened and its body checked (exact keys, `v`, an armored signature of at most 16384 bytes, a gate text). Every fault
//   is a `CryptoError` with the hub's code; nothing of a box is trusted for being there (the caller checks the device's
//   signature inside it).
// - `sealEntry`, `signatureEntry`: a person's `signature` entry, sealed to the device and the reader.
// - `readEntries` (`GET /v1/deploy-targets/{id}/entries`, page by page while `more`, at most `MAX_PAGES`),
//   `readNewest` (the same entries from the newest backward, until its caller has enough) and `postSignature`
//   (`POST /v1/deploy-targets/{id}/signatures`): the Agent API only.
import { fail } from '../crypto/errors';
import * as F from '../crypto/fields';
import * as hpke from '../crypto/hpke';
import type { KeyPair } from '../crypto/keys';
import { P } from '../crypto/labels';
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, utf8 } from '../encoding/bytes';
import { isUuid7, uuid7 } from '../encoding/ids';
import { bodyJson, canonical, isPlainObject, parseJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import type { RequestsContext } from '../requests/client';
import { armoredBlob } from './sshsig';

export const VERSION = 1;
export const ENC_ALG = 'HPKE-X25519-A256GCM';
export const KINDS = ['proposal', 'signature', 'status'] as const;
export type EntryKind = (typeof KINDS)[number];
export type Recipient = 'reader' | 'device';

const HEADER_KEYS = ['v', 'id', 'target', 'kind', 'ts', 'meta', 'enc_alg'];
const META_KEYS: Readonly<Record<EntryKind, readonly string[]>> = {
  proposal: ['not_after', 'request'],
  signature: ['fingerprint', 'request'],
  status: ['deployed'],
};
const RECIPIENTS: Readonly<Record<EntryKind, readonly Recipient[]>> = {
  proposal: ['reader'],
  signature: ['device', 'reader'],
  status: ['reader'],
};
const BODY_KEYS: Readonly<Record<EntryKind, readonly string[]>> = {
  proposal: ['sig', 'text', 'v'],
  signature: ['sig', 'v'],
  status: ['sig', 'text', 'v'],
};
const MAX_TEXT: Readonly<Record<EntryKind, number>> = { proposal: 1024, signature: 0, status: 16384 };
/** The largest entry the hub takes (`size_exceeded`, 413). */
export const MAX_ENTRY_BYTES = 65536;
const MIN_BOX_BYTES = 48;
/** The page size of a read (the ADR's largest) and the pages one read follows at most. */
export const PAGE_LIMIT = 50;
export const MAX_PAGES = 40;

const HEADER_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const SECOND_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
const REQUEST_ID = /^[0-9a-f]{64}$/;
const FINGERPRINT = /^SHA256:[A-Za-z0-9+/]{43}$/;

/** One entry's header. */
export interface EntryHeader {
  readonly v: number;
  readonly id: string;
  readonly target: string;
  readonly kind: EntryKind;
  readonly ts: string;
  readonly meta: Readonly<Record<string, string>>;
  readonly enc_alg: string;
}

/** An entry as stored. */
export interface Entry {
  readonly header: EntryHeader;
  readonly boxes: Readonly<Record<string, string>>;
}

/** An opened body: the signature, and the text of a proposal or a status. */
export interface EntryBody {
  readonly sig: string;
  readonly text: string | null;
}

/** Whether `value` is a time of `form` that names a real moment (`Date.parse` round trip). */
function validTime(value: unknown, form: RegExp): value is string {
  if (typeof value !== 'string' || !form.test(value)) return false;
  const at = Date.parse(value);
  return Number.isFinite(at) && new Date(at).toISOString().slice(0, 19) === value.slice(0, 19);
}

/** The text of a gate: printable ASCII with LF line ends and a final LF, at most `limit` bytes. */
export function isGateText(text: unknown, limit: number): text is string {
  return typeof text === 'string' && text.endsWith('\n') && text.length <= limit && /^[\x20-\x7e\n]*$/.test(text);
}

function checkMeta(kind: EntryKind, value: unknown): Record<string, string> {
  const meta = F.requireKeys(value, META_KEYS[kind]);
  if (kind !== 'status' && !(typeof meta.request === 'string' && REQUEST_ID.test(meta.request))) fail('header_invalid');
  if (kind === 'proposal' && !validTime(meta.not_after, SECOND_TIME)) fail('header_invalid');
  if (kind === 'signature' && !(typeof meta.fingerprint === 'string' && FINGERPRINT.test(meta.fingerprint))) {
    fail('header_invalid');
  }
  if (
    kind === 'status' &&
    !(meta.deployed === '' || (typeof meta.deployed === 'string' && REQUEST_ID.test(meta.deployed)))
  ) {
    fail('header_invalid');
  }
  return meta as Record<string, string>;
}

/** The exact keys and formats of a header (`non_ascii` for a string outside printable ASCII). */
export function checkHeader(value: unknown): EntryHeader {
  const header = F.requireKeys(value, HEADER_KEYS);
  canonical(header);
  if (header.v !== VERSION || header.enc_alg !== ENC_ALG) fail('header_invalid');
  if (!isUuid7(header.id) || !isUuid7(header.target)) fail('header_invalid');
  if (!validTime(header.ts, HEADER_TIME)) fail('header_invalid');
  if (!(KINDS as readonly unknown[]).includes(header.kind)) fail('header_invalid');
  checkMeta(header.kind as EntryKind, header.meta);
  return header as unknown as EntryHeader;
}

/** `info` of a box: `P || "deploy-entry\0" || recipient || "\0" || canonical(header)`. */
export function boxInfo(recipient: Recipient, header: EntryHeader): Uint8Array<ArrayBuffer> {
  return concat(P, utf8('deploy-entry\0'), utf8(recipient), new Uint8Array([0]), canonical(header));
}

/** What the hub checks without opening (ADR-849 section 3.4): key sets, formats, kind, target, the boxes of the kind. */
export function checkEntry(
  value: unknown,
  kind: EntryKind,
  target: string,
): { header: EntryHeader; boxes: Map<Recipient, Uint8Array> } {
  const entry = F.requireKeys(value, ['header', 'boxes']);
  const header = checkHeader(entry.header);
  if (header.kind !== kind || header.target !== target) fail('header_invalid');
  const boxes = entry.boxes;
  const names = RECIPIENTS[kind];
  if (!isPlainObject(boxes) || Object.keys(boxes).sort().join() !== [...names].sort().join()) fail('header_invalid');
  const raw = new Map<Recipient, Uint8Array>();
  for (const name of names) {
    const box = b64uDecode(boxes[name]);
    if (box.length < MIN_BOX_BYTES) fail('header_invalid');
    raw.set(name, box);
  }
  return { header, boxes: raw };
}

function checkBody(kind: EntryKind, value: unknown): EntryBody {
  const body = F.requireKeys(value, BODY_KEYS[kind]);
  if (body.v !== VERSION || typeof body.sig !== 'string') fail('header_invalid');
  armoredBlob(body.sig);
  if (kind === 'signature') return { sig: body.sig, text: null };
  if (!isGateText(body.text, MAX_TEXT[kind])) fail('header_invalid');
  return { sig: body.sig, text: body.text };
}

/** Checks an entry as the hub does and opens the box of `recipient` with `key`; returns its header and body. */
export async function openEntry(
  value: unknown,
  kind: EntryKind,
  target: string,
  recipient: Recipient,
  key: KeyPair,
): Promise<{ header: EntryHeader; body: EntryBody }> {
  const { header, boxes } = checkEntry(value, kind, target);
  const plain = await hpke.open(key, boxInfo(recipient, header), boxes.get(recipient)!);
  let parsed: unknown;
  try {
    parsed = parseJson(plain);
  } catch {
    fail('header_invalid');
  }
  return { header, body: checkBody(kind, parsed) };
}

/** Seals `body` to each recipient of the header's kind (`recipients`: name -> 32-byte X25519 key). */
export async function sealEntry(
  value: EntryHeader,
  body: Record<string, unknown>,
  recipients: Readonly<Record<Recipient, Uint8Array>>,
): Promise<Entry> {
  const header = checkHeader(value);
  checkBody(header.kind, body);
  const plain = bodyJson(body);
  const boxes: Record<string, string> = {};
  for (const name of RECIPIENTS[header.kind]) {
    boxes[name] = b64uEncode(await hpke.seal(recipients[name], boxInfo(name, header), plain));
  }
  // within `MAX_ENTRY_BYTES` by construction: a checked body holds at most 1024 + 16384 bytes of text and signature
  return { header, boxes };
}

/** A person's `signature` entry for `request` with the armored signature of the key of `fingerprint`. */
export function signatureEntry(
  target: { readonly id: string; readonly deviceKem: Uint8Array; readonly readerKem: Uint8Array },
  request: string,
  fingerprint: string,
  sig: string,
  now: number,
): Promise<Entry> {
  const header: EntryHeader = {
    v: VERSION,
    id: uuid7(now),
    target: target.id,
    kind: 'signature',
    ts: formatTime(now),
    meta: { fingerprint, request },
    enc_alg: ENC_ALG,
  };
  return sealEntry(header, { sig, v: VERSION }, { device: target.deviceKem, reader: target.readerKem });
}

/** One entry of a page as the hub lists it. */
export interface Listed {
  readonly seq: number;
  readonly received: string;
  /** The entry as the hub answered it; opened and checked only by its reader. */
  readonly entry: unknown;
}

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};

/** One page of `GET .../entries`, checked strictly: ascending `seq` above `start`, or with `newest` descending below it;
 *  `next` the last one. */
export function pageOf(
  answer: unknown,
  start: number,
  newest = false,
): { entries: Listed[]; more: boolean; next: number } {
  if (!isPlainObject(answer) || Object.keys(answer).sort().join() !== 'entries,more,next') return invalid();
  if (!Array.isArray(answer.entries) || typeof answer.more !== 'boolean') return invalid();
  let last = start;
  const entries: Listed[] = [];
  for (const item of answer.entries) {
    if (!isPlainObject(item) || Object.keys(item).sort().join() !== 'entry,received,seq') return invalid();
    const seq = item.seq as number;
    if (!Number.isSafeInteger(seq) || seq < 1 || (newest ? seq >= last : seq <= last)) return invalid();
    if (!validTime(item.received, HEADER_TIME)) return invalid();
    last = seq;
    entries.push({ seq: last, received: item.received, entry: item.entry });
  }
  if (answer.next !== last) return invalid();
  return { entries, more: answer.more, next: last };
}

const enc = encodeURIComponent;

/** What one read of a mailbox found, in the order of `seq`; `cut` when more entries exist than the read follows. */
export interface Mailbox {
  readonly entries: readonly Listed[];
  readonly cut: boolean;
}

/** Every entry of a target above `from` (absent: from the start), page by page of `limit` while `more`, at most
 *  `MAX_PAGES` pages; `cut` when more entries exist than one read follows. */
export async function readEntries(
  context: Pick<RequestsContext, 'client'>,
  target: string,
  from = 0,
  limit = PAGE_LIMIT,
): Promise<{ entries: Listed[]; cut: boolean }> {
  const entries: Listed[] = [];
  let after = from;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const answer = await context.client.request(
      'GET',
      `/v1/deploy-targets/${enc(target)}/entries?after=${after}&limit=${limit}`,
    );
    const read = pageOf(answer, after);
    entries.push(...read.entries);
    after = read.next;
    if (!read.more) return { entries, cut: false };
  }
  return { entries, cut: true };
}

/** The newest entries of a target, page by page of `limit` backward until `enough` (given what was read so far, the
 *  newest first) or the first entry; `cut` when `MAX_PAGES` pages were not enough. */
export async function readNewest(
  context: Pick<RequestsContext, 'client'>,
  target: string,
  limit: number,
  enough: (newestFirst: readonly Listed[]) => boolean | Promise<boolean>,
): Promise<Mailbox> {
  const entries: Listed[] = [];
  // above every `seq`: the first page starts at the newest entry
  let before = Number.MAX_SAFE_INTEGER;
  let done = false;
  for (let page = 0; page < MAX_PAGES && !done; page += 1) {
    const answer = await context.client.request(
      'GET',
      `/v1/deploy-targets/${enc(target)}/entries?before=${before}&limit=${limit}`,
    );
    const read = pageOf(answer, before, true);
    entries.push(...read.entries);
    before = read.next;
    done = !read.more || (await enough(entries));
  }
  return { entries: entries.reverse(), cut: !done };
}

/** `POST /v1/deploy-targets/{id}/signatures` with one sealed entry; answers its `seq`. */
export async function postSignature(context: Pick<RequestsContext, 'client'>, entry: Entry): Promise<number> {
  const answer = await context.client.request('POST', `/v1/deploy-targets/${enc(entry.header.target)}/signatures`, {
    body: entry,
  });
  if (!isPlainObject(answer) || !Number.isSafeInteger(answer.seq) || (answer.seq as number) < 1) return invalid();
  return answer.seq as number;
}
