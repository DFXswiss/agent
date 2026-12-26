// The request text of a production deploy (`dfx-deploy-approval-v1`, ADR-849 section 3.3): an exact port of the
// receiving device's gate (`text_lines`, `parse_request`, `expect_line`, `check_fields`, `check_artifacts`,
// `check_time`): these lines in this order, one space after each name, LF line ends and a final LF, printable ASCII, at
// most 1024 bytes, any number of `artifact` lines (one `source`, one image, or npm packages each once), at most 24
// hours of validity. The approval page refuses to offer signing for every text the gate would refuse, with the reason.
//
// `parseStatus` reads the device's signed status (`dfx-deploy-status-v1`, the gate's `write_status`): its target, time,
// deployed commit and request, and the result lines of its last run (`approved <request> <commit> <principal=fpr,...>`,
// `rejected <request> <reason>`, `failed <request>`), which say what the device counted against its own list.
import { sha256 } from '../crypto/subtle';
import { toHex, utf8 } from '../encoding/bytes';
import { checkTime as checkWindow, type TextRefused } from '../release/releaseText';

export const VERSION_LINE = 'dfx-deploy-approval-v1';
export const STATUS_LINE = 'dfx-deploy-status-v1';
/** The gate's `ENVIRONMENTS`: each environment with its branch. */
const ENVIRONMENTS: Readonly<Record<string, string>> = { dev: 'develop', stg: 'staging', prd: 'main' };
const MAX_REQUEST_BYTES = 1024;
const MAX_STATUS_BYTES = 16384;
const SHA = /^[0-9a-f]{40}$/;
const REPO = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9._-]{1,100}$/;
const TARGET = /^[a-z0-9][a-z0-9.-]{0,62}(\/[a-z0-9@][a-z0-9.@-]{0,62}){1,3}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
const NONCE = /^[0-9a-f]{32}$/;
const REQUEST_ID = /^[0-9a-f]{64}$/;
const IMAGE = /^image [a-z0-9]+([._-][a-z0-9]+)*\/[a-z0-9]+([._-][a-z0-9]+)*@sha256:[0-9a-f]{64}$/;
const NPM = /^npm (@[a-z0-9._-]+\/)?[a-z0-9._-]+@[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$/;
const FIELDS = ['repository', 'environment', 'branch', 'target', 'commit', 'base', 'rollback'] as const;
const TAIL = ['issued', 'not-after', 'nonce'] as const;

/** Why the gate refuses a text (the reasons of `parse_request`, `check_fields` and `check_time`, in their order). */
export const REQUEST_REASONS = [
  'too_large',
  'not_ascii',
  'no_final_newline',
  'first_line',
  'line',
  'extra_line',
  'repository',
  'environment_branch',
  'target',
  'commit',
  'base',
  'rollback',
  'artifact',
  'time',
  'nonce',
  'not_after_before_issued',
  'too_long',
  'issued_in_future',
  'expired',
] as const;
export type RequestReason = (typeof REQUEST_REASONS)[number];

/** A text the gate refuses, with its reason. */
export class RequestRefused extends Error {
  readonly reason: RequestReason;

  constructor(reason: RequestReason) {
    super(reason);
    this.name = 'RequestRefused';
    this.reason = reason;
  }
}

function refuse(reason: RequestReason): never {
  throw new RequestRefused(reason);
}

/** A parsed deploy request: its exact text, its request ID and each value as the text names it. */
export interface DeployRequest {
  readonly text: string;
  /** The lower-case hex SHA-256 of the text, as the gate computes it. */
  readonly requestId: string;
  /** Every line after the first as `[name, value]`, in the text's order (the page shows each one, unabridged). */
  readonly lines: readonly (readonly [string, string])[];
  readonly repository: string;
  readonly environment: string;
  readonly branch: string;
  readonly target: string;
  readonly commit: string;
  /** `none` or a commit. */
  readonly base: string;
  readonly rollback: boolean;
  readonly artifacts: readonly string[];
  /** Unix ms. */
  readonly issued: number;
  readonly notAfter: number;
  readonly nonce: string;
}

/** `parse_time`: `YYYY-MM-DDTHH:MM:SSZ` of a date that exists (`strptime` refuses February 30th, hour 24 or the year 0). */
function parseTime(value: string, reason: RequestReason = 'time'): number {
  if (!TIME.test(value) || value.startsWith('0000')) refuse(reason);
  const at = Date.parse(value);
  if (!Number.isFinite(at) || new Date(at).toISOString().slice(0, 19) !== value.slice(0, 19)) refuse(reason);
  return at;
}

/** `text_lines`: size, printable ASCII with LF, a final LF; the lines without the last LF. */
function textLines(text: string, limit: number): string[] {
  if (utf8(text).length > limit) refuse('too_large');
  if (!/^[\x20-\x7e\n]*$/.test(text)) refuse('not_ascii');
  if (!text.endsWith('\n')) refuse('no_final_newline');
  return text.slice(0, -1).split('\n');
}

/** `expect_line`: line `pos` starts with `<key> `; its value. */
function expectLine(lines: readonly string[], pos: number, key: string): string {
  const line = lines[pos];
  if (line === undefined || !line.startsWith(`${key} `)) refuse('line');
  return line.slice(key.length + 1);
}

/** `check_artifacts`: exactly `source`, exactly one image with its digest, or npm packages each named once. */
function checkArtifacts(artifacts: readonly string[]): void {
  if (artifacts.length === 1 && artifacts[0] === 'source') return;
  if (artifacts.length === 1 && IMAGE.test(artifacts[0]!)) return;
  const names = artifacts.map((item) => {
    const spec = item.slice('npm '.length);
    return spec.slice(0, spec.lastIndexOf('@'));
  });
  if (artifacts.length > 0 && artifacts.every((item) => NPM.test(item)) && new Set(names).size === names.length) return;
  refuse('artifact');
}

/** `parse_request` with `check_fields`; `RequestRefused` with the gate's reason otherwise. */
export async function parseRequest(text: string): Promise<DeployRequest> {
  const lines = textLines(text, MAX_REQUEST_BYTES);
  if (lines[0] !== VERSION_LINE) refuse('first_line');
  const fields: Record<string, string> = {};
  const order: [string, string][] = [];
  let pos = 1;
  for (const key of FIELDS) {
    fields[key] = expectLine(lines, pos, key);
    order.push([key, fields[key]!]);
    pos += 1;
  }
  const artifacts: string[] = [];
  while (pos < lines.length && lines[pos]!.startsWith('artifact ')) {
    artifacts.push(lines[pos]!.slice('artifact '.length));
    order.push(['artifact', artifacts.at(-1)!]);
    pos += 1;
  }
  for (const key of TAIL) {
    fields[key] = expectLine(lines, pos, key);
    order.push([key, fields[key]!]);
    pos += 1;
  }
  if (pos !== lines.length) refuse('extra_line');
  if (!REPO.test(fields.repository!)) refuse('repository');
  const environment = fields.environment!;
  if (!Object.hasOwn(ENVIRONMENTS, environment) || ENVIRONMENTS[environment] !== fields.branch) {
    refuse('environment_branch');
  }
  if (!TARGET.test(fields.target!)) refuse('target');
  if (!SHA.test(fields.commit!)) refuse('commit');
  if (fields.base !== 'none' && !SHA.test(fields.base!)) refuse('base');
  if (fields.rollback !== 'no' && fields.rollback !== 'yes') refuse('rollback');
  checkArtifacts(artifacts);
  const issued = parseTime(fields.issued!);
  const notAfter = parseTime(fields['not-after']!);
  if (!NONCE.test(fields.nonce!)) refuse('nonce');
  return {
    text,
    requestId: toHex(await sha256(utf8(text))),
    lines: order,
    repository: fields.repository!,
    environment,
    branch: fields.branch!,
    target: fields.target!,
    commit: fields.commit!,
    base: fields.base!,
    rollback: fields.rollback === 'yes',
    artifacts,
    issued,
    notAfter,
    nonce: fields.nonce!,
  };
}

/** `check_time` at `now` (Unix ms): the gate's one time window, shared with the release request
 *  (`release/releaseText.ts` `checkTime`: not-after after issued, at most 24 hours, issued at most 5 minutes ahead, not
 *  expired), its refusal as this request's. */
export function checkTime(request: Pick<DeployRequest, 'issued' | 'notAfter'>, now: number): void {
  try {
    checkWindow(request, now);
  } catch (caught) {
    // its four reasons are reasons of this request as well
    refuse((caught as TextRefused).reason as RequestReason);
  }
}

/** The compare `base...commit` on GitHub, or null for a first deploy (base `none`). */
export function compareUrl(request: Pick<DeployRequest, 'repository' | 'base' | 'commit'>): string | null {
  if (request.base === 'none') return null;
  return `https://github.com/${request.repository}/compare/${request.base}...${request.commit}`;
}

/** The commit on GitHub. */
export const commitUrl = (request: Pick<DeployRequest, 'repository' | 'commit'>): string =>
  `https://github.com/${request.repository}/commit/${request.commit}`;

/** An image artifact's name and digest, or null for `source` and npm. */
export function imageOf(artifact: string): { readonly name: string; readonly digest: string } | null {
  if (!IMAGE.test(artifact)) return null;
  const [name, digest] = artifact.slice('image '.length).split('@') as [string, string];
  return { name, digest };
}

// --- the device's status ---

/** One result line of the device's last run. */
export interface StatusResult {
  readonly kind: 'approved' | 'rejected' | 'failed';
  readonly request: string;
  /** The rest of the line as the gate wrote it: the commit and the counted keys, or the reason. */
  readonly detail: string;
}

/** The device's signed status. */
export interface DeviceStatus {
  readonly target: string;
  /** Unix ms of the run. */
  readonly time: number;
  /** The deployed commit, or null. */
  readonly deployed: string | null;
  /** The request ID deployed last, or null. */
  readonly request: string | null;
  readonly results: readonly StatusResult[];
}

/** A status text of the gate's `write_status`; another form is `RequestRefused`. */
export function parseStatus(text: string): DeviceStatus {
  const lines = textLines(text, MAX_STATUS_BYTES);
  if (lines[0] !== STATUS_LINE) refuse('first_line');
  const target = expectLine(lines, 1, 'target');
  const time = parseTime(expectLine(lines, 2, 'time'));
  const deployed = expectLine(lines, 3, 'deployed');
  const request = expectLine(lines, 4, 'request');
  if (!TARGET.test(target)) refuse('target');
  if (deployed !== 'none' && !SHA.test(deployed)) refuse('commit');
  if (request !== 'none' && !REQUEST_ID.test(request)) refuse('line');
  const results: StatusResult[] = [];
  for (const line of lines.slice(5)) {
    const match = /^(approved|rejected|failed) ([0-9a-f]{64})(?: (.*))?$/.exec(line);
    if (match !== null) {
      results.push({ kind: match[1] as StatusResult['kind'], request: match[2]!, detail: match[3] ?? '' });
    }
  }
  return {
    target,
    time,
    deployed: deployed === 'none' ? null : deployed,
    request: request === 'none' ? null : request,
    results,
  };
}
