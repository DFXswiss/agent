// The bodies of the device request `github.pull_status` (KOR-48, ADR-084 section 2,
// `contracts/requests/github.pull_status.*.json`): the request names the organization, the workgroup, optionally the
// task and 1-50 distinct pull requests; the one final answer lists a `pull_state` per pull request (found with GitHub's
// fields, or not found with a code) or fails with a code of `requests/bodies.ts` (`github_not_connected`, `forbidden`
// among them). Anything else is refused like a forged response. The checks register themselves with
// `requests/bodies.ts` when this module loads (with the pull-request code, after the first load, 06-web.md section
// 12.2); `status.ts` imports it before it sends a request.
import { isUuid7 } from '../encoding/ids';
import { isRecord } from '../registry';
import { isInt, keysAre, matches, optionalUuid, registerKind } from '../requests/bodies';

/** Pull requests of one `github.pull_status` request at most. */
export const PULLS_MAX = 50;
/** `owner/name` as GitHub spells it (03-api.md section 9). */
export const PULL_REPO_RE = /^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/;
/** Codes of a pull request the device could not read (`pull_state` with `found: false`). */
export const PULL_CODES = ['not_found', 'repo_not_accessible', 'repo_not_allowed', 'upstream_error'] as const;
export type PullCode = (typeof PULL_CODES)[number];
/** A full object ID: 40 hex digits (SHA-1 repository) or 64 (SHA-256; `contracts/ops/objects.json` `sha`). */
const SHA_RE = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
/** Characters a branch name never holds besides control characters (`contracts/ops/objects.json` `branch`). */
const BRANCH_BAD_RE = /[ ~^:?*[\\]/;
/** The address of a pull request (`contracts/ops/objects.json` `url`): https only. */
const PULL_URL_RE = /^https:\/\/[!-~]{1,2048}$/;
/** `updated_at` as the contract writes it (UTC, optional fraction). */
const UPDATED_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$/;
/** The largest number of a pull request the contracts allow. */
const NUMBER_MAX = 2 ** 31 - 1;
/** GitHub's `mergeable_state` (display only): a lower-case word. */
const MERGEABLE_STATE_RE = /^[a-z_]{1,32}$/;
/** A GitHub login (`contracts/ops/objects.json` `github_login`). */
const LOGIN_RE = /^[A-Za-z0-9-]{1,39}(\[bot\])?$/;

/** Codes of a migration finding (HOT-54, ADR-504 section 6, `contracts/requests/objects.json` `migration_check`). */
export const MIGRATION_CODES = ['changed', 'name', 'taken', 'duplicate', 'gap', 'requires'] as const;
export type MigrationCode = (typeof MIGRATION_CODES)[number];
const SERIES_RE = /^[a-z][a-z0-9_-]{0,31}$/;
/** Findings, new migrations and overlaps a migration check lists at most each. */
const MIGRATION_LIST_MAX = 20;
/** The smallest migration ID (ADR-504 section 1: 14 digits); every number of four digits is below it. */
export const FIRST_MIGRATION_ID = 10_000_000_000_000;
/** The largest version: an ID of 14 digits. */
const VERSION_MAX = 99_999_999_999_999;

/** The migration numbers or IDs of an open pull request against its base (HOT-54, ADR-504 section 6); only when the
 * base declares series. */
export interface MigrationCheck {
  /** Merging would leave a number twice, a gap, an ID that is not unique, a broken requirement or a changed migration
   * on the base. */
  readonly blocked: boolean;
  readonly findings: readonly {
    readonly series: string;
    readonly code: MigrationCode;
    readonly file: string;
    /** The number the file has to take, in a series with IDs a suggested ID (null for `changed` and `requires`, and in
     * a series with IDs also while no ID exists yet or none fits 14 digits). */
    readonly free: number | null;
  }[];
  /** The new migrations; `late`: the highest ID of the series on the base that a late one applies after. */
  readonly added: readonly { readonly series: string; readonly version: number; readonly late?: number }[];
  /** Other pull requests on the same base that take one of these numbers or IDs (a hint). */
  readonly overlaps: readonly { readonly number: number; readonly series: string; readonly version: number }[];
}

/** A pull request a `github.pull_status` request names. */
export interface PullTarget {
  readonly repo: string;
  readonly number: number;
}

/** The state of one pull request in the answer of `github.pull_status`. */
export type PullState =
  | {
      readonly repo: string;
      readonly number: number;
      readonly found: true;
      readonly title: string;
      readonly state: 'open' | 'closed';
      readonly draft: boolean;
      readonly merged: boolean;
      /** GitHub computes it asynchronously: null while unknown. */
      readonly mergeable: boolean | null;
      readonly mergeable_state: string;
      readonly head_ref: string;
      readonly head_sha: string;
      /** The repository of the head branch (another one for a fork), null when GitHub names none (deleted fork). */
      readonly head_repo: string | null;
      readonly base_ref: string;
      readonly url: string;
      readonly updated_at: string;
      /** The GitHub login that opened the pull request (ADR-113); null or absent when unknown (an older device). */
      readonly opened_by?: string | null;
      readonly migrations?: MigrationCheck;
    }
  | { readonly repo: string; readonly number: number; readonly found: false; readonly code: PullCode };

const FOUND_KEYS = [
  'repo',
  'number',
  'found',
  'title',
  'state',
  'draft',
  'merged',
  'mergeable',
  'mergeable_state',
  'head_ref',
  'head_sha',
  'head_repo',
  'base_ref',
  'url',
  'updated_at',
] as const;

/** A branch name as `contracts/ops/objects.json` `branch` allows it: 1-200 characters, no control character. */
const isBranch = (value: unknown): value is string =>
  typeof value === 'string' &&
  value.length >= 1 &&
  value.length <= 200 &&
  !/^[/.-]/.test(value) &&
  !BRANCH_BAD_RE.test(value) &&
  [...value].every((char) => char.charCodeAt(0) > 0x1f && char.charCodeAt(0) !== 0x7f);

const isPullNumber = (value: unknown): value is number => isInt(value, 1, NUMBER_MAX);

const isPullTarget = (value: unknown): value is PullTarget =>
  isRecord(value) &&
  keysAre(value, ['repo', 'number']) &&
  matches(value.repo, PULL_REPO_RE) &&
  isPullNumber(value.number);

/** 1..`PULLS_MAX` pull requests, each named once (the repository compared in lower case). */
function isPullList(value: unknown): value is PullTarget[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > PULLS_MAX || !value.every(isPullTarget)) return false;
  return new Set(value.map((item) => `${item.repo.toLowerCase()}#${item.number}`)).size === value.length;
}

const isSeries = (value: unknown): value is string => matches(value, SERIES_RE);
const isVersion = (value: unknown): value is number => isInt(value, 0, VERSION_MAX);

const isList = (value: unknown, item: (entry: unknown) => boolean): boolean =>
  Array.isArray(value) && value.length <= MIGRATION_LIST_MAX && value.every(item);

const isFinding = (value: unknown): boolean =>
  isRecord(value) &&
  keysAre(value, ['series', 'code', 'file', 'free']) &&
  isSeries(value.series) &&
  (MIGRATION_CODES as readonly unknown[]).includes(value.code) &&
  typeof value.file === 'string' &&
  value.file.length >= 1 &&
  value.file.length <= 255 &&
  (value.free === null || isInt(value.free, 1, Number.MAX_SAFE_INTEGER));

const isAdded = (value: unknown): boolean =>
  isRecord(value) &&
  keysAre(value, ['series', 'version'], ['late']) &&
  isSeries(value.series) &&
  isVersion(value.version) &&
  (value.late === undefined || isInt(value.late, FIRST_MIGRATION_ID, VERSION_MAX));

const isOverlap = (value: unknown): boolean =>
  isRecord(value) &&
  keysAre(value, ['number', 'series', 'version']) &&
  isPullNumber(value.number) &&
  isSeries(value.series) &&
  isVersion(value.version);

/** A `migration_check` exactly as the contract allows it (HOT-54, ADR-504 section 6). */
export const isMigrationCheck = (value: unknown): value is MigrationCheck =>
  isRecord(value) &&
  keysAre(value, ['blocked', 'findings', 'added', 'overlaps']) &&
  typeof value.blocked === 'boolean' &&
  isList(value.findings, isFinding) &&
  isList(value.added, isAdded) &&
  isList(value.overlaps, isOverlap);

/** One `pull_state` exactly as the contract allows it. */
export function isPullState(value: unknown): value is PullState {
  if (!isRecord(value) || !matches(value.repo, PULL_REPO_RE) || !isPullNumber(value.number)) return false;
  if (value.found === false)
    return (
      keysAre(value, ['repo', 'number', 'found', 'code']) && (PULL_CODES as readonly unknown[]).includes(value.code)
    );
  return (
    value.found === true &&
    keysAre(value, FOUND_KEYS, ['opened_by', 'migrations']) &&
    (value.opened_by === undefined || value.opened_by === null || matches(value.opened_by, LOGIN_RE)) &&
    (value.migrations === undefined || isMigrationCheck(value.migrations)) &&
    typeof value.title === 'string' &&
    value.title.length <= 1024 &&
    (value.state === 'open' || value.state === 'closed') &&
    typeof value.draft === 'boolean' &&
    typeof value.merged === 'boolean' &&
    (value.mergeable === null || typeof value.mergeable === 'boolean') &&
    matches(value.mergeable_state, MERGEABLE_STATE_RE) &&
    isBranch(value.head_ref) &&
    matches(value.head_sha, SHA_RE) &&
    (value.head_repo === null || matches(value.head_repo, PULL_REPO_RE)) &&
    isBranch(value.base_ref) &&
    matches(value.url, PULL_URL_RE) &&
    matches(value.updated_at, UPDATED_RE)
  );
}

/** A request body of the contract (never a follow-up). */
export const validPullRequest = (body: Record<string, unknown>, followUp: boolean): boolean =>
  !followUp &&
  keysAre(body, ['org_id', 'wg_id', 'pulls'], ['task_id']) &&
  isUuid7(body.org_id) &&
  isUuid7(body.wg_id) &&
  optionalUuid(body.task_id) &&
  isPullList(body.pulls);

/** The `done` answer of the contract (a `failed` one is checked by `requests/bodies.ts`). */
export const validPullResponse = (body: Record<string, unknown>): boolean =>
  body.step === 'done' &&
  keysAre(body, ['step', 'pulls']) &&
  Array.isArray(body.pulls) &&
  body.pulls.length >= 1 &&
  body.pulls.length <= PULLS_MAX &&
  body.pulls.every(isPullState);

registerKind('github.pull_status', { request: validPullRequest, response: validPullResponse });
