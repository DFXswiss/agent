// Keys in sealed text and their resolution (ADR-906 section 2, "Keys everywhere"; work package WM-06). In a sealed
// text - a prompt, an agent's output, a whiteboard entry, a task's description - the reader's client turns a key into a
// link and the text stays unchanged. A key is `<prefix>-<number>` as the grammar of section 6 writes it: a prefix of
// one upper-case letter and up to nine upper-case letters or digits, a hyphen and a number of one to nine digits
// (leading zeros are taken: `SEC-012` names 12), standing alone - not inside a longer word or number.
//
// Only a key whose prefix is a current or former prefix of a topic the reader has opened becomes a link; every other
// match stays plain text, and so does every key for a reader who cannot open the organization's sealed events
// (invariant 16). The link resolves the key when it is followed: `GET /v1/orgs/{org}/topics/{topic}/keys/{number}`
// (WM-03) through the topic that holds the prefix now, then through one that held it before; two topics that hold it
// alike are ambiguous and resolve nothing, never a guess.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { topicsOfPrefix, type WorkNames } from './names';

/** The highest key number (`task_key_number`, `KEY_NUMBER_MAX` of the hub). */
export const KEY_NUMBER_MAX = 999_999_999;

/** A key standing alone in a text: not after a letter, digit, `-`, `_` or `/`, not before a letter, digit or `-`. */
const KEY_IN_TEXT = /(?<![A-Za-z0-9_/-])([A-Z][A-Z0-9]{0,9})-([0-9]{1,9})(?![A-Za-z0-9-])/g;

/**
 * An address in a text - `scheme://…` or `www.…`, up to the next white space or bracket: a key inside it (its path,
 * query or fragment) is part of the address and stays text.
 */
const URL_IN_TEXT = /(?:\b[A-Za-z][A-Za-z0-9+.-]*:\/\/|\bwww\.)[^\s<>"'`()[\]{}]+/g;

/** The spans `[start, end)` of the addresses in `text`. */
function urlSpans(text: string): (readonly [number, number])[] {
  return [...text.matchAll(URL_IN_TEXT)].map((match) => [match.index!, match.index! + match[0].length] as const);
}

/** One piece of a text: plain text or a key. */
export type KeyPiece =
  | { readonly kind: 'text'; readonly text: string }
  | { readonly kind: 'key'; readonly text: string; readonly prefix: string; readonly number: number };

/**
 * `text` in pieces, each key of a known prefix (`known`) a piece of its own; the pieces joined are `text`. A number of
 * zero names no key and stays text, and so does a key inside an address (`URL_IN_TEXT`).
 */
export function keyPieces(text: string, known: (prefix: string) => boolean): KeyPiece[] {
  const pieces: KeyPiece[] = [];
  const urls = urlSpans(text);
  let at = 0;
  for (const match of text.matchAll(KEY_IN_TEXT)) {
    const [whole, prefix, digits] = match as unknown as [string, string, string];
    const number = Number(digits);
    const inUrl = urls.some(([start, end]) => match.index! >= start && match.index! < end);
    if (number === 0 || inUrl || !known(prefix)) continue;
    if (match.index! > at) pieces.push({ kind: 'text', text: text.slice(at, match.index) });
    pieces.push({ kind: 'key', text: whole, prefix, number });
    at = match.index! + whole.length;
  }
  if (at < text.length) pieces.push({ kind: 'text', text: text.slice(at) });
  return pieces;
}

/** Whether `prefix` is a current or former prefix of a topic of `names`. */
export function knownPrefix(names: WorkNames, prefix: string): boolean {
  const { current, former } = topicsOfPrefix(names, prefix);
  return current.length > 0 || former.length > 0;
}

/** Why a key resolves to no task. */
export type KeyMiss = 'ambiguous' | 'not_found' | 'unavailable';

export type KeyResolution =
  | {
      readonly status: 'found';
      readonly task: string;
      /** True for a key the task no longer holds: a number from before it left the topic, or a former prefix of the
       *  topic (it keeps resolving for good; the link form of the task page says so, WM-08). Absent otherwise. */
      readonly former?: true;
    }
  | { readonly status: 'missed'; readonly reason: KeyMiss };

/** The topics a prefix is resolved through, in order; null when two topics hold it alike (module comment). */
export function resolutionOrder(names: WorkNames, prefix: string): string[] | null {
  const { current, former } = topicsOfPrefix(names, prefix);
  if (current.length > 1) return null;
  if (current.length === 1) return former.length > 1 ? [current[0]!] : [current[0]!, ...former];
  return former.length > 1 ? null : former;
}

/** Resolves `prefix-number` in `org` to the task it names, for this reader (module comment). */
export async function resolveKey(
  context: Pick<TasksContext, 'client'>,
  org: string,
  names: WorkNames,
  prefix: string,
  number: number,
): Promise<KeyResolution> {
  if (!Number.isSafeInteger(number) || number < 1 || number > KEY_NUMBER_MAX) {
    return { status: 'missed', reason: 'not_found' };
  }
  const order = resolutionOrder(names, prefix);
  if (order === null) return { status: 'missed', reason: 'ambiguous' };
  for (const topic of order) {
    try {
      const body = await context.client.request(
        'GET',
        `/v1/orgs/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/keys/${number}`,
      );
      if (!isRecord(body) || typeof body.task_id !== 'string') return { status: 'missed', reason: 'unavailable' };
      const former = body.current === false || !topicsOfPrefix(names, prefix).current.includes(topic);
      return { status: 'found', task: body.task_id, ...(former && { former: true as const }) };
    } catch (error) {
      if (!(error instanceof HubError) || error.code !== 'not_found')
        return { status: 'missed', reason: 'unavailable' };
    }
  }
  return { status: 'missed', reason: 'not_found' };
}
