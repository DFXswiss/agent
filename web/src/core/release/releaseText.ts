// The signed release request of the one-step production release of DFXswiss/agent (`dfx-agent-release-v1`, ADR-1821
// section 3), an exact port of the rules of the receiving device's gate for this text and its time (the twin of
// `agent_hub.release.text`): these lines in this order, one space, LF line ends and a final LF,
// printable ASCII, at most 1024 bytes, every value fixed or checked, at most 24 hours of validity. The page refuses every
// text the gate would refuse, each with its reason, and shows only a text that parsed.
import { sha256 } from '../crypto/subtle';
import { toHex, utf8 } from '../encoding/bytes';

export const RELEASE_LINE = 'dfx-agent-release-v1';
export const RELEASE_REPOSITORY = 'DFXswiss/agent';
export const RELEASE_TARGET = 'agent-core/agent-hub';
export const RELEASE_HEAD_BRANCH = 'staging';
/** The fields after the first line, in their order (`RELEASE_ORDER` of the gate). */
export const RELEASE_ORDER = [
  'repository',
  'environment',
  'target',
  'pull',
  'branch',
  'base',
  'head-branch',
  'head',
  'tree',
  'artifact',
  'issued',
  'not-after',
  'nonce',
] as const;
export type ReleaseField = (typeof RELEASE_ORDER)[number];
const FIXED: Partial<Record<ReleaseField, string>> = {
  repository: RELEASE_REPOSITORY,
  environment: 'prd',
  target: RELEASE_TARGET,
  branch: 'main',
  'head-branch': RELEASE_HEAD_BRANCH,
  artifact: 'source',
};
const MAX_REQUEST_BYTES = 1024;
const MAX_VALIDITY_MS = 24 * 3_600_000;
const MAX_SKEW_MS = 5 * 60_000;
const SHA = /^[0-9a-f]{40}$/;
const PULL = /^[1-9][0-9]{0,9}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
const NONCE = /^[0-9a-f]{32}$/;

/** Why a text is no release request the gate would take (the reasons of `parse_release` and `check_time`). */
export const TEXT_REASONS = [
  'too_large',
  'not_ascii',
  'no_final_newline',
  'first_line',
  'line',
  'extra_line',
  'fixed_value',
  'pull',
  'sha',
  'same_commit',
  'time',
  'nonce',
  'not_after_before_issued',
  'too_long',
  'issued_in_future',
  'expired',
] as const;
export type TextReason = (typeof TEXT_REASONS)[number];

/** A refused text, with its reason. */
export class TextRefused extends Error {
  readonly reason: TextReason;

  constructor(reason: TextReason) {
    super(reason);
    this.name = 'TextRefused';
    this.reason = reason;
  }
}

function refuse(reason: TextReason): never {
  throw new TextRefused(reason);
}

/** A parsed release request: its exact text, its request ID (SHA-256 hex of the text) and each value. */
export interface ReleaseRequest {
  readonly text: string;
  readonly requestId: string;
  /** Every line after the first as `[field, value]`, in the text's order (the page shows each one). */
  readonly lines: readonly (readonly [ReleaseField, string])[];
  readonly pull: number;
  readonly base: string;
  readonly head: string;
  readonly tree: string;
  /** Unix ms. */
  readonly issued: number;
  readonly notAfter: number;
  readonly nonce: string;
}

function parseTime(value: string): number {
  if (!TIME.test(value)) refuse('time');
  const at = Date.parse(value);
  // a date that does not exist (February 30th, hour 24) is no time, as `strptime` refuses it
  if (!Number.isFinite(at) || new Date(at).toISOString().slice(0, 19) !== value.slice(0, 19)) refuse('time');
  return at;
}

/** `parse_release` of the gate: the lines, their order and every value; `TextRefused` with the reason otherwise. */
export async function parseRelease(text: string): Promise<ReleaseRequest> {
  if (utf8(text).length > MAX_REQUEST_BYTES) refuse('too_large');
  if (!/^[\x20-\x7e\n]*$/.test(text)) refuse('not_ascii');
  if (!text.endsWith('\n')) refuse('no_final_newline');
  const lines = text.slice(0, -1).split('\n');
  if (lines[0] !== RELEASE_LINE) refuse('first_line');
  const fields = {} as Record<ReleaseField, string>;
  RELEASE_ORDER.forEach((key, index) => {
    const line = lines[index + 1];
    if (line === undefined || !line.startsWith(`${key} `)) refuse('line');
    fields[key] = line.slice(key.length + 1);
  });
  if (lines.length !== RELEASE_ORDER.length + 1) refuse('extra_line');
  for (const [key, value] of Object.entries(FIXED)) {
    if (fields[key as ReleaseField] !== value) refuse('fixed_value');
  }
  if (!PULL.test(fields.pull)) refuse('pull');
  for (const key of ['base', 'head', 'tree'] as const) if (!SHA.test(fields[key])) refuse('sha');
  if (fields.base === fields.head) refuse('same_commit');
  const issued = parseTime(fields.issued);
  const notAfter = parseTime(fields['not-after']);
  if (!NONCE.test(fields.nonce)) refuse('nonce');
  return {
    text,
    requestId: toHex(await sha256(utf8(text))),
    lines: RELEASE_ORDER.map((key) => [key, fields[key]] as const),
    pull: Number(fields.pull),
    base: fields.base,
    head: fields.head,
    tree: fields.tree,
    issued,
    notAfter,
    nonce: fields.nonce,
  };
}

/** `check_time` of the gate at `now` (Unix ms): not-after after issued, at most 24 hours, issued at most 5 minutes
 *  ahead, not expired. */
export function checkTime(request: Pick<ReleaseRequest, 'issued' | 'notAfter'>, now: number): void {
  if (request.notAfter < request.issued) refuse('not_after_before_issued');
  if (request.notAfter - request.issued > MAX_VALIDITY_MS) refuse('too_long');
  if (request.issued - now > MAX_SKEW_MS) refuse('issued_in_future');
  if (now > request.notAfter) refuse('expired');
}
