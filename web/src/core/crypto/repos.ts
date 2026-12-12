// The sealed fields of the central repository overview (ADR-1035 section 5, 04-crypto.md section 4.11c), twin of
// `agent_runner.crypto.repos`. Every key derives from the workgroup key `WK_e` of the watched entry's workgroup:
//
// - `k_rw = HKDF(WK_e, info=P || "repo-watch")`: the name of a watched repository, `canonical({"repo": "<owner>/<name>"})`
//   zero-padded to `WATCH_BYTES`, `nonce(12) || AES-256-GCM(k_rw, padded, AAD)`,
//   `AAD = P || "repo-watch\0" || org || "\0" || wg || "\0" || epoch || "\0" || watch_id`;
// - `k_rp = HKDF(WK_e, info=P || "repo-pull")`: the body of a pull request (body JSON with the keys of `PULL_KEYS`),
//   zero-padded to a multiple of `PULL_BLOCK`, `AAD = P || "repo-pull\0" || watch_id || "\0" || epoch || "\0" || tag`;
// - `k_rt = HKDF(WK_e, info=P || "repo-pull-tag")`: `tag = b64u(HMAC-SHA256(k_rt, canonical({"number": n, "repo":
//   "<owner>/<name>"})))` with the repository in lower case; `openPull` recomputes it, so a hub can move a body to no
//   other pull request, entry or epoch.
//
// `openWatch` and `openPull` refuse a text of another form (`header_invalid`) and one that does not open
// (`decrypt_failed`).
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { concat, copy, fromUtf8, utf8 } from '../encoding/bytes';
import { canonical } from '../encoding/json';
import * as aead from './aead';
import { fail } from './errors';
import * as F from './fields';
import { hkdfAesKey, hkdfHmacKey, KEY_BYTES } from './kdf';
import { label } from './labels';
import type { Secret } from './secret';
import { subtle } from './subtle';

export const WATCH = 'repo-watch';
export const PULL = 'repo-pull';
export const TAG = 'repo-pull-tag';
export const WATCH_BYTES = 160;
export const WATCH_SEALED_BYTES = 12 + WATCH_BYTES + 16;
export const PULL_BLOCK = 256;
export const PULL_MAX = 2048;
export const PULL_KEYS = ['author', 'base', 'head', 'number', 'repo', 'title', 'updated_at'] as const;
const REPO_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
const MAX_EPOCH = 2 ** 31 - 1;

export interface PullBody {
  readonly author: string;
  readonly base: string;
  readonly head: string;
  readonly number: number;
  readonly repo: string;
  readonly title: string;
  readonly updated_at: string;
}

/** The keys of the overview under one workgroup epoch. */
export interface RepoKeys {
  readonly watch: CryptoKey;
  readonly pull: CryptoKey;
  readonly tag: CryptoKey;
}

function workgroupBytes(workgroupKey: Secret): Secret {
  if (workgroupKey.length !== KEY_BYTES) fail('header_invalid');
  return workgroupKey;
}

export async function repoKeys(workgroupKey: Secret): Promise<RepoKeys> {
  const key = workgroupBytes(workgroupKey);
  const [watch, pull, tag] = await Promise.all([
    hkdfAesKey(key, label(WATCH)),
    hkdfAesKey(key, label(PULL)),
    hkdfHmacKey(key, label(TAG)),
  ]);
  return { watch, pull, tag };
}

/** `<owner>/<name>` as GitHub allows it, else `header_invalid`. */
export function repoName(repo: unknown): string {
  if (typeof repo !== 'string' || !REPO_RE.test(repo)) fail('header_invalid');
  return repo;
}

function epochText(epoch: unknown): string {
  if (typeof epoch !== 'number' || !Number.isInteger(epoch) || epoch < 1 || epoch > MAX_EPOCH) fail('header_invalid');
  return String(epoch);
}

export interface WatchBinding {
  readonly org: string;
  readonly wg: string;
  readonly epoch: number;
  readonly watchId: string;
}

export function watchAad(binding: WatchBinding): Uint8Array<ArrayBuffer> {
  const parts = [F.uuid(binding.org), F.uuid(binding.wg), epochText(binding.epoch), F.uuid(binding.watchId)];
  return concat(label(`${WATCH}\0`), utf8(parts.join('\0')));
}

function unpad(padded: Uint8Array): Uint8Array {
  let end = padded.length;
  while (end > 0 && padded[end - 1] === 0) end -= 1;
  return padded.subarray(0, end);
}

function parse(text: Uint8Array): unknown {
  try {
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(text)) as unknown;
  } catch {
    return fail('header_invalid');
  }
}

/** The b64u sealed name of a watched repository (the manage page of an org admin). */
export async function sealWatch(key: CryptoKey, binding: WatchBinding, repo: string): Promise<string> {
  const text = canonical({ repo: repoName(repo) });
  const padded = new Uint8Array(WATCH_BYTES);
  padded.set(text);
  return b64uEncode(await aead.sealBlob(key, padded, watchAad(binding)));
}

/** The repository of a sealed name. */
export async function openWatch(key: CryptoKey, binding: WatchBinding, sealed: unknown): Promise<string> {
  const blob = b64uDecode(sealed, WATCH_SEALED_BYTES);
  const text = unpad(await aead.openBlob(key, blob, watchAad(binding)));
  const data = parse(text);
  if (typeof data !== 'object' || data === null || Array.isArray(data) || Object.keys(data).join() !== 'repo') {
    fail('header_invalid');
  }
  const repo = repoName((data as { repo: unknown }).repo);
  if (fromUtf8(canonical({ repo })) !== fromUtf8(text)) fail('header_invalid');
  return repo;
}

/** The tag of pull request `number` of `repo`. */
export async function pullTag(key: CryptoKey, repo: string, number: number): Promise<string> {
  const text = canonical({ number, repo: repoName(repo).toLowerCase() });
  return b64uEncode(new Uint8Array(await subtle.sign('HMAC', key, copy(text))));
}

export function pullAad(watchId: string, epoch: number, tag: string): Uint8Array<ArrayBuffer> {
  const parts = [F.uuid(watchId), epochText(epoch), F.b64uBytes(tag, 32)];
  return concat(label(`${PULL}\0`), utf8(parts.join('\0')));
}

/** The body JSON of a pull request as the runner writes it: sorted keys, no whitespace, UTF-8. */
export function pullBodyText(body: PullBody): string {
  return JSON.stringify(Object.fromEntries(PULL_KEYS.map((name) => [name, body[name]])));
}

function isBody(data: unknown): data is PullBody {
  if (typeof data !== 'object' || data === null || Array.isArray(data)) return false;
  const record = data as Record<string, unknown>;
  return (
    Object.keys(record).sort().join() === [...PULL_KEYS].join() &&
    ['author', 'base', 'head', 'title', 'updated_at'].every((name) => typeof record[name] === 'string') &&
    typeof record.number === 'number' &&
    Number.isInteger(record.number) &&
    (record.number as number) >= 1
  );
}

/** The body of a sealed pull request whose recomputed tag is `tag`. */
export async function openPull(
  keys: RepoKeys,
  watchId: string,
  epoch: number,
  tag: string,
  sealed: unknown,
): Promise<PullBody> {
  if (typeof sealed !== 'string') fail('header_invalid');
  const blob = b64uDecode(sealed);
  if ((blob.length - 28) % PULL_BLOCK !== 0 || blob.length > PULL_MAX + 28 || blob.length < 28 + PULL_BLOCK) {
    fail('header_invalid');
  }
  const text = unpad(await aead.openBlob(keys.pull, blob, pullAad(watchId, epoch, tag)));
  const data = parse(text);
  if (!isBody(data)) return fail('header_invalid');
  repoName(data.repo);
  if (
    pullBodyText(data) !== new TextDecoder().decode(text) ||
    (await pullTag(keys.tag, data.repo, data.number)) !== tag
  ) {
    fail('header_invalid');
  }
  return data;
}
