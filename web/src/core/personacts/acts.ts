// The acts of a person on GitHub through their own connected account (ADR-3726, rule E-102): what the platform refuses,
// a person may do as they may on github.com. Everything goes through the Agent API: the request `github.person_act` is
// sealed to the platform's central executor (ADR-538), which writes it with the person's account, and GitHub judges the
// right at the write.
//
// - `loadActs`: `GET /v1/orgs/{org}/person-acts?repo=&number=`: the right GitHub gives the person's account in the
//   repository, as the hub read it in the background, every act on the pull request with why GitHub would refuse it
//   (`refusal`) or what the person passes over with it (`conditions`), and the newest acts; null for a pull request the
//   organization does not keep and the person did not name yet.
// - `askPull`: names a pull request of a repository the hub does not keep (`POST /v1/orgs/{org}/person-pulls`); the hub
//   reads it in the background, and `outside` of the page says how far it is. Until it is read, no fact is known.
// - `orderAct`: one act with exactly the head the page showed and every condition the person confirmed; the hub refuses a
//   list that leaves one out (`conditions_changed`), and `openConditions` reads the present ones from that refusal.
// - `sealAct`: the sealed request alone, for a release, whose approval takes it along (`releaseApproval.send`), and for
//   an act an agent of the person asked for (`askedOf`), which the person's confirmation takes along
//   (`account/stepConfirmations.ts`).
// - `nameAccount`: tells the hub which GitHub account is the person's, from their own sealed record, so it can read the
//   account's rights. The name proves nothing: the executor confirms it from the record before every write.
import type { Envelope } from '../crypto/request';
import { KIND, openGithubBody } from '../github/connection';
import { isBranch, isSha } from '../merges/model';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isInt, keysAre, LOGIN_RE, matches, registerKind } from '../requests/bodies';
import { deviceKeys, devicesFor, prepareRequest, RequestError, type RequestsContext } from '../requests/client';

export const PERSON_ACT = 'github.person_act';

/** The acts on a pull request, in the order the page shows them. */
export const PULL_ACTS = ['merge', 'ready', 'approve', 'close', 'reopen'] as const;
export type PullAct = (typeof PULL_ACTS)[number];
/** `rollout`: the approval of a release merged on GitHub; nothing is written there. */
export const ACTS = [...PULL_ACTS, 'rerun', 'dispatch', 'rollout'] as const;
export type Act = (typeof ACTS)[number];
export const METHODS = ['merge', 'squash', 'rebase'] as const;
export type Method = (typeof METHODS)[number];
export const ROLES = ['none', 'read', 'triage', 'write', 'maintain', 'admin'] as const;
export type Role = (typeof ROLES)[number];
export const RIGHT_REASONS = ['account_unknown', 'right_unread'] as const;

/** What the executor reports (`contracts/common.json` `person_act_outcome`). */
export const ACT_OUTCOMES = [
  'done',
  'act_not_connected',
  'act_no_access',
  'act_refused',
  'act_stale',
  'act_invalid',
  'act_unclear',
] as const;
/** Why nothing came of an act; `act_unanswered`: its request ended without an answer; `act_unconfirmed`: the executor
 *  reported the merge of a release, and the hub's facts never showed it. */
export const ACT_FAILURES: readonly string[] = [
  ...ACT_OUTCOMES.filter((outcome) => outcome !== 'done'),
  'act_unanswered',
  'act_unconfirmed',
];

const TEXT_MAX = 1024;
const SIGNATURE_MAX = 16384;
const REPO = /^[a-z0-9_.-]{1,100}\/[a-z0-9_.-]{1,100}$/;
const RUN_MAX = Number.MAX_SAFE_INTEGER;
const NUMBER_MAX = 2 ** 31 - 1;
export const WORKFLOW = /^[A-Za-z0-9._-]{1,95}\.ya?ml$/;

/** The release approval that goes with the merge of a release. */
export interface Approval {
  readonly text: string;
  readonly signature: string;
  readonly key: string;
}

/** What a person decided on; every field that is not of the act is absent. */
export type Order =
  | {
      readonly act: PullAct;
      readonly repo: string;
      readonly number: number;
      readonly base: string;
      readonly head_sha: string;
      readonly method?: Method;
    }
  | {
      readonly act: 'rerun';
      readonly repo: string;
      readonly run_id: number;
      /** The failed jobs alone; absent for the whole run. */
      readonly failed_only?: true;
    }
  | { readonly act: 'dispatch'; readonly repo: string; readonly workflow: string; readonly branch: string };

const NONE = {
  number: null,
  base: null,
  head_sha: null,
  method: null,
  run_id: null,
  workflow: null,
  branch: null,
  approval: null,
};

/** The sealed body of an order: every field, null where it is not of the act; `failed_only` only where it is true. */
const sealedBody = (order: Order, approval: Approval | null): Record<string, unknown> => ({
  ...NONE,
  ...order,
  repo: order.repo.toLowerCase(),
  approval,
});

const isApproval = (value: unknown): boolean =>
  isRecord(value) &&
  keysAre(value, ['text', 'signature', 'key']) &&
  matches(value.text, /^[ -~\n]+$/, TEXT_MAX) &&
  matches(value.signature, /^[ -~\n]+$/, SIGNATURE_MAX) &&
  matches(value.key, /^[A-Za-z0-9_-]{87}$/);

/** The fields of each act with their form; every other one is null. */
const FORMS: Readonly<Record<string, (value: unknown) => boolean>> = {
  number: (value) => isInt(value, 1, NUMBER_MAX),
  base: isBranch,
  head_sha: isSha,
  method: (value) => (METHODS as readonly unknown[]).includes(value),
  run_id: (value) => isInt(value, 1, RUN_MAX),
  workflow: (value) => matches(value, WORKFLOW),
  branch: isBranch,
};
const OF_PULL = ['number', 'base', 'head_sha'];
const FIELDS: ReadonlyMap<unknown, readonly string[]> = new Map([
  ...PULL_ACTS.map((act) => [act, act === 'merge' ? [...OF_PULL, 'method'] : OF_PULL] as const),
  ['rerun', ['run_id']],
  ['dispatch', ['workflow', 'branch']],
]);

function isAct(body: Record<string, unknown>): boolean {
  const fields = FIELDS.get(body.act);
  return (
    fields !== undefined &&
    Object.entries(FORMS).every(([name, fits]) => (fields.includes(name) ? fits(body[name]) : body[name] === null))
  );
}

registerKind(PERSON_ACT, {
  request: (body, followUp) =>
    !followUp &&
    keysAre(body, ['act', 'repo', ...Object.keys(NONE)], ['failed_only']) &&
    (body.failed_only === undefined || (body.failed_only === true && body.act === 'rerun')) &&
    matches(body.repo, REPO) &&
    isAct(body) &&
    (body.approval === null || (body.act === 'merge' && isApproval(body.approval))),
  response: (body) =>
    body.step === 'done' &&
    keysAre(body, ['step', 'outcome'], ['login']) &&
    (ACT_OUTCOMES as readonly unknown[]).includes(body.outcome) &&
    (body.login === undefined || matches(body.login, LOGIN_RE)),
});

/** Where the act belongs: the organization, or for a release the workgroup it is approved in. */
export type Place = { readonly org: string } | { readonly wg: string };

/** The sealed request to the central executor the hub prefers, if the verified logs confirm its keys; null when none is
 *  online. Never to another device: no runner device writes as a person. */
export async function sealAct(
  context: RequestsContext,
  place: Place,
  order: Order,
  approval: Approval | null = null,
): Promise<Envelope | null> {
  const { preferred: device } = await devicesFor(context, 'person_act', place);
  if (device === null || deviceKeys(context.store, device) === null) return null;
  return (await prepareRequest(context, { device, kind: PERSON_ACT, body: sealedBody(order, approval) })).envelope;
}

// --- the hub's answers ---

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const CODE = /^[a-z][a-z0-9_]{0,63}$/;
const STATES = ['open', 'closed', 'merged'] as const;
const ACT_STATES = ['waiting', 'done', 'failed'] as const;

const invalid = (): never => {
  throw new HubError('unavailable', 200);
};
const orNull = (value: unknown, check: (item: unknown) => boolean): boolean => value === null || check(value);
const oneOf =
  (list: readonly unknown[]) =>
  (value: unknown): boolean =>
    list.includes(value);
const isTime = (value: unknown): boolean => matches(value, TIME);
const isCode = (value: unknown): boolean => matches(value, CODE);
const areTexts = (value: unknown): value is string[] =>
  Array.isArray(value) && value.every((item) => typeof item === 'string' && item !== '');

/** An act an agent asks its person for: the order, and what the person passes over with it. */
export interface AskedAct {
  readonly order: Order;
  readonly over: readonly string[];
}

/** The act of a confirmation (`api/objects.json#/$defs/person_act_asked`), null for anything out of form: nothing is
 *  sealed that the person did not see whole. */
export function askedOf(value: unknown): AskedAct | null {
  if (!isRecord(value) || !keysAre(value, ['act', 'repo', 'failed_only', 'passed_over', ...Object.keys(FORMS)]))
    return null;
  const { act, repo, failed_only: only, passed_over: over } = value;
  if (!isAct(value) || !matches(repo, REPO) || !areTexts(over)) return null;
  if (only !== false && !(only === true && act === 'rerun')) return null;
  const fields = FIELDS.get(act)!.map((name) => [name, value[name]] as const);
  const order = { act, repo, ...Object.fromEntries(fields), ...(only && { failed_only: only }) };
  return { order: order as unknown as Order, over };
}

/** The right GitHub gives the person's account in the repository. */
export interface GithubRight {
  readonly account_id: number | null;
  readonly role: Role | null;
  readonly read_at: string | null;
  /** Why the hub does not know the right: no account named, or not read lately. */
  readonly reason: (typeof RIGHT_REASONS)[number] | null;
}

export const isRight = (value: unknown): value is GithubRight =>
  isRecord(value) &&
  orNull(value.account_id, (id) => isInt(id, 1, RUN_MAX)) &&
  orNull(value.role, oneOf(ROLES)) &&
  orNull(value.read_at, isTime) &&
  orNull(value.reason, oneOf(RIGHT_REASONS));

/** An act with what holds it now: `refusal` is GitHub's own or the missing right, `conditions` what the person passes
 *  over. */
export interface Offer<A extends string = PullAct> {
  readonly act: A;
  readonly refusal: string | null;
  readonly conditions: readonly string[];
}

export const isOffer =
  <A extends string>(acts: readonly A[]) =>
  (value: unknown): value is Offer<A> =>
    isRecord(value) && oneOf(acts)(value.act) && orNull(value.refusal, isCode) && areTexts(value.conditions);

/** One act as the hub keeps it. */
export interface PersonAct {
  readonly id: string;
  readonly act: Act;
  readonly person_id: string;
  readonly head_sha: string | null;
  readonly passed_over: readonly string[];
  readonly role: Role | null;
  readonly created_at: string;
  readonly state: (typeof ACT_STATES)[number];
  readonly outcome: string | null;
  readonly outcome_at: string | null;
}

export const isPersonAct = (value: unknown): value is PersonAct =>
  isRecord(value) &&
  matches(value.id, UUID) &&
  oneOf(ACTS)(value.act) &&
  matches(value.person_id, UUID) &&
  orNull(value.head_sha, isSha) &&
  areTexts(value.passed_over) &&
  orNull(value.role, oneOf(ROLES)) &&
  isTime(value.created_at) &&
  oneOf(ACT_STATES)(value.state) &&
  orNull(value.outcome, isCode) &&
  orNull(value.outcome_at, isTime);

/** How far the read of a pull request is whose repository the hub does not keep. `unknown`: GitHub shows the platform no
 *  such pull request, or not to this person; `unread`: GitHub did not answer; null while the first read is awaited. */
export const READS = ['read', 'unread', 'unknown'] as const;
export interface Outside {
  readonly outcome: (typeof READS)[number] | null;
  readonly waiting: boolean;
  readonly asked_at: string;
  readonly read_at: string | null;
}

/** What is known of the pull request itself. */
export interface Facts {
  readonly state: (typeof STATES)[number];
  readonly draft: boolean;
  readonly base: string;
  /** The head branch. */
  readonly head: string;
  readonly head_sha: string;
}
type NoFacts = { readonly [Name in keyof Facts]: null };

/** What the caller may do on one pull request with their own account. The facts are null only for a pull request
 *  outside the kept repositories that was not read. */
export type PersonActs = (Facts | NoFacts) & {
  readonly repo: string;
  readonly number: number;
  readonly right: GithubRight;
  readonly acts: readonly Offer[];
  /** The workgroup the release is approved in, null for every other pull request or without write access there. */
  readonly release_wg: string | null;
  readonly newest: readonly PersonAct[];
  /** The read of a pull request of a repository the hub does not keep, null for a kept one. */
  readonly outside: Outside | null;
};

const isOutside = (value: unknown): value is Outside =>
  isRecord(value) &&
  orNull(value.outcome, oneOf(READS)) &&
  typeof value.waiting === 'boolean' &&
  isTime(value.asked_at) &&
  orNull(value.read_at, isTime);

const areFacts = (value: Record<string, unknown>): boolean =>
  oneOf(STATES)(value.state) &&
  typeof value.draft === 'boolean' &&
  matches(value.base, /./, 255) &&
  matches(value.head, /./, 255) &&
  isSha(value.head_sha);
const areNoFacts = (value: Record<string, unknown>): boolean =>
  isOutside(value.outside) &&
  value.outside.outcome !== 'read' &&
  ['state', 'draft', 'base', 'head', 'head_sha'].every((name) => value[name] === null);

const isPage = (value: unknown, repo: string, number: number): value is PersonActs =>
  isRecord(value) &&
  value.repo === repo.toLowerCase() &&
  value.number === number &&
  orNull(value.outside, isOutside) &&
  (areFacts(value) || areNoFacts(value)) &&
  isRight(value.right) &&
  Array.isArray(value.acts) &&
  value.acts.every(isOffer(PULL_ACTS)) &&
  orNull(value.release_wg, (wg) => matches(wg, UUID)) &&
  Array.isArray(value.newest) &&
  value.newest.every(isPersonAct);

type Client = Pick<RequestsContext, 'client'>;
const path = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/person-acts`;

export async function loadActs(
  context: Client,
  org: string,
  { repo, number }: { readonly repo: string; readonly number: number },
): Promise<PersonActs | null> {
  const query = new URLSearchParams({ repo, number: String(number) });
  try {
    const answer = await context.client.request('GET', `${path(org)}?${query.toString()}`);
    return isPage(answer, repo, number) ? answer : invalid();
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** Asks the hub to read a pull request of a repository it does not keep (module comment): the page as it is now, null
 *  where the organization is not the person's. */
export async function askPull(
  context: Client,
  org: string,
  { repo, number }: { readonly repo: string; readonly number: number },
): Promise<PersonActs | null> {
  try {
    const target = `/v1/orgs/${encodeURIComponent(org)}/person-pulls`;
    const answer = await context.client.request('POST', target, { body: { repo, number } });
    return isPage(answer, repo, number) ? answer : invalid();
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** Orders `order` past exactly the conditions `over` (module comment); `no_device` when no central executor is online. */
export async function orderAct(
  context: RequestsContext,
  org: string,
  order: Order,
  over: readonly string[],
): Promise<PersonAct> {
  const request = await sealAct(context, { org }, order);
  if (request === null) throw new RequestError('no_device');
  const answer = await context.client.request('POST', path(org), { body: { ...order, passed_over: over, request } });
  const made = isRecord(answer) ? answer.act : null;
  return isPersonAct(made) && made.act === order.act ? made : invalid();
}

/** The conditions of a refusal `conditions_changed`, null for every other error. */
export function openConditions(error: unknown): readonly string[] | null {
  if (!(error instanceof HubError) || !isRecord(error.detail) || error.detail.reason !== 'conditions_changed')
    return null;
  return areTexts(error.detail.open_conditions) ? error.detail.open_conditions : null;
}

/** Names the person's connected GitHub account to the hub; false when none is connected. */
export async function nameAccount(context: RequestsContext): Promise<boolean> {
  let record: unknown;
  try {
    const answer = await context.client.request('GET', `/v1/me/credentials/${KIND}`);
    record = isRecord(answer) ? answer.record : null;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return false;
    throw error;
  }
  const { body } = await openGithubBody(context, record);
  await context.client.request('PUT', '/v1/me/github-account', { body: { account_id: body.user_id } });
  return true;
}

// --- the runs of the branch ---

/** A run GitHub Actions made for a branch, as the hub keeps it. */
export interface Run {
  readonly id: number;
  readonly attempt: number;
  readonly workflow: string | null;
  readonly head_sha: string;
  readonly status: string;
  readonly conclusion: string | null;
  readonly created_at: string;
}

const isRun = (value: unknown): value is Run =>
  isRecord(value) &&
  isInt(value.id, 1, RUN_MAX) &&
  isInt(value.attempt, 1, RUN_MAX) &&
  orNull(value.workflow, (name) => typeof name === 'string') &&
  isSha(value.head_sha) &&
  isCode(value.status) &&
  orNull(value.conclusion, isCode) &&
  isTime(value.created_at);

/** The newest runs of `branch`, newest first, and the workflows the hub knows (`GET /v1/orgs/{org}/workflow-runs`). */
export async function loadRuns(
  context: Client,
  org: string,
  repo: string,
  branch: string,
): Promise<{ readonly runs: readonly Run[]; readonly workflows: readonly string[] }> {
  const query = new URLSearchParams({ repo, branch });
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/workflow-runs?${query}`);
  if (!isRecord(answer) || !Array.isArray(answer.runs) || !answer.runs.every(isRun)) return invalid();
  const { workflows } = answer;
  if (!Array.isArray(workflows)) return invalid();
  const names = workflows.map((item: unknown) =>
    isRecord(item) && matches(item.workflow, WORKFLOW) ? item.workflow : invalid(),
  );
  return { runs: answer.runs, workflows: names };
}
