// The acts of a person on GitHub through their own connected account (ADR-3726, rule E-102): what the platform refuses,
// a person may do as they may on github.com. Everything goes through the Agent API: the request `github.person_act` is
// sealed to the platform's central executor (ADR-538), which writes it with the person's account, and GitHub judges the
// right at the write.
//
// - `loadActs`: `GET /v1/orgs/{org}/person-acts?repo=&number=`: the right GitHub gives the person's account in the
//   repository, as the hub read it in the background, every act on the pull request with why GitHub would refuse it
//   (`refusal`) or what the person passes over with it (`conditions`), and the newest acts; null for a pull request the
//   organization does not keep.
// - `orderAct`: one act with exactly the head the page showed and every condition the person confirmed; the hub refuses a
//   list that leaves one out (`conditions_changed`), and `openConditions` reads the present ones from that refusal.
// - `sealAct`: the sealed request alone, for a release, whose approval takes it along (`releaseApproval.send`).
// - `nameAccount`: tells the hub which GitHub account is the person's, from their own sealed record, so it can read the
//   account's rights. The name proves nothing: the executor confirms it from the record before every write.
// - `accountStore`: the account named last with its login, which the hub never learns; the page names it to the person
//   before an act, and the order carries its number, so another account by then refuses it (`account_changed`).
// - `nameAccountOnce`: the same at the start of the app, so the right is known before a page asks for it.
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
  | { readonly act: 'rerun'; readonly repo: string; readonly run_id: number }
  | { readonly act: 'dispatch'; readonly repo: string; readonly workflow: string; readonly branch: string };

const NONE = {
  number: null,
  base: null,
  head_sha: null,
  method: null,
  run_id: null,
  workflow: null,
  branch: null,
  node_id: null,
  approval: null,
};

/** What goes into the sealed body beside the order: the pull request's node ID (`READIES`) and a release's approval. */
export interface Beside {
  readonly node?: string | null;
  readonly approval?: Approval;
}

/** The acts that may mark a draft ready: only they name the node ID, the one draft the executor may mark. */
const READIES: readonly unknown[] = ['merge', 'ready'];

/** The sealed body of an order: every field, null where it is not of the act. */
const sealedBody = (order: Order, { node = null, approval }: Beside): Record<string, unknown> => ({
  ...NONE,
  ...order,
  repo: order.repo.toLowerCase(),
  node_id: READIES.includes(order.act) ? node : null,
  approval: approval ?? null,
});

const isNode = (value: unknown): boolean => matches(value, /^[A-Za-z0-9_=+/-]{1,128}$/);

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
    keysAre(body, ['act', 'repo', ...Object.keys(NONE)]) &&
    matches(body.repo, REPO) &&
    isAct(body) &&
    (body.node_id === null ? body.act !== 'ready' : READIES.includes(body.act) && isNode(body.node_id)) &&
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
  beside: Beside = {},
): Promise<Envelope | null> {
  const { preferred: device } = await devicesFor(context, 'person_act', place);
  if (device === null || deviceKeys(context.store, device) === null) return null;
  return (await prepareRequest(context, { device, kind: PERSON_ACT, body: sealedBody(order, beside) })).envelope;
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

/** The right GitHub gives the person's account in the repository. */
export interface GithubRight {
  readonly account_id: number | null;
  readonly role: Role | null;
  readonly read_at: string | null;
  /** Why the hub does not know the right: no account named, or not read lately. */
  readonly reason: (typeof RIGHT_REASONS)[number] | null;
}

export const isNodeOrNull = (value: unknown): value is string | null => orNull(value, isNode);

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

/** What the caller may do on one pull request with their own account. */
export interface PersonActs {
  readonly repo: string;
  readonly number: number;
  readonly state: (typeof STATES)[number];
  readonly draft: boolean;
  readonly base: string;
  /** The head branch. */
  readonly head: string;
  readonly head_sha: string;
  /** GitHub's GraphQL ID of the pull request, null while the hub has not read it. */
  readonly node_id: string | null;
  readonly right: GithubRight;
  readonly acts: readonly Offer[];
  /** The workgroup the release is approved in, null for every other pull request or without write access there. */
  readonly release_wg: string | null;
  readonly newest: readonly PersonAct[];
}

const isPage = (value: unknown, repo: string, number: number): value is PersonActs =>
  isRecord(value) &&
  value.repo === repo.toLowerCase() &&
  value.number === number &&
  oneOf(STATES)(value.state) &&
  typeof value.draft === 'boolean' &&
  matches(value.base, /./, 255) &&
  matches(value.head, /./, 255) &&
  isSha(value.head_sha) &&
  isNodeOrNull(value.node_id) &&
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

/** Orders `order` past exactly the conditions `over` (module comment), with the node ID and the account the page showed; `no_device`
 *  when no central executor is online. */
export async function orderAct(
  context: RequestsContext,
  org: string,
  order: Order,
  over: readonly string[],
  { node = null, account = null }: { readonly node?: string | null; readonly account?: number | null } = {},
): Promise<PersonAct> {
  const request = await sealAct(context, { org }, order, { node });
  if (request === null) throw new RequestError('no_device');
  const answer = await context.client.request('POST', path(org), {
    body: { ...order, passed_over: over, request, ...(account !== null && { account_id: account }) },
  });
  const made = isRecord(answer) ? answer.act : null;
  return isPersonAct(made) && made.act === order.act ? made : invalid();
}

/** The conditions of a refusal `conditions_changed`, null for every other error. */
export function openConditions(error: unknown): readonly string[] | null {
  if (!(error instanceof HubError) || !isRecord(error.detail) || error.detail.reason !== 'conditions_changed')
    return null;
  return areTexts(error.detail.open_conditions) ? error.detail.open_conditions : null;
}

/** The person's GitHub account as their own record names it. */
export interface Account {
  readonly id: number;
  readonly login: string;
}

const accounts = new WeakMap<object, Account>();
const listeners = new Set<() => void>();

/** The account named last in the running app (`context`), null before; `subscribe` for `useSyncExternalStore`. */
export const accountStore = {
  of: (context: object): Account | null => accounts.get(context) ?? null,
  subscribe: (listener: () => void): (() => void) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
};

/** Names the person's connected GitHub account to the hub; its number, null when none is connected. */
export async function nameAccount(context: RequestsContext): Promise<number | null> {
  let record: unknown;
  try {
    const answer = await context.client.request('GET', `/v1/me/credentials/${KIND}`);
    record = isRecord(answer) ? answer.record : null;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
  const { body } = await openGithubBody(context, record);
  accounts.set(context, { id: body.user_id, login: body.login });
  listeners.forEach((listener) => listener());
  await context.client.request('PUT', '/v1/me/github-account', { body: { account_id: body.user_id } });
  return body.user_id;
}

/** The apps that named the account since they started. */
const named = new WeakSet<object>();

/** Names the account once per running app, so the hub knows the right before the person opens a page that needs it; an
 *  attempt that failed is repeated with the next call. */
export async function nameAccountOnce(context: RequestsContext): Promise<void> {
  if (named.has(context)) return;
  named.add(context);
  try {
    await nameAccount(context);
  } catch {
    named.delete(context);
  }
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
