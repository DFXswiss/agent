// The automation of one task in the web client (ADR-906 section 8; work package WM-15b): the runs of every rule on the
// task and the offer to start an agent on it, read and answered through the routes of WM-14 (03-api.md section 4.6.15):
//
// - `GET /v1/tasks/{task}/rule-runs?before&limit` - the runs on the task, newest first (`task:read` of a member of its
//   workgroup; a support person reads none, invariant 16); the hub names no total of them, only the next page.
// - `GET /v1/tasks/{task}/offers?before&limit` - the offers on the task, newest first; at most one is open, and an open
//   one is always the newest (a rule makes an offer only while none is open, and an open offer whose person may no
//   longer write the task lapses when the next one is made), so the task page reads the newest alone.
// - `POST /v1/tasks/{task}/offers/{offer}/answer {answer}` - `taken` or `dismissed`, once, by the person the offer was
//   made to (one made to nobody by whoever may write the task); an answered or lapsed offer is `409 conflict` `state`.
//   The hub starts nothing: the page answers `taken` only after it started the agent itself (decision 3 of the
//   coordinator for WM-15b, ADR-906 "Built by WM-15a"), so no offer reads as taken without an agent started there.
//
// A rule's audit rows of the task (`task.fields`, `task.close`, `task.watch`, `task.offer`) are the hub's own rows that
// name the rule and its run (`detail.rule_id`, `detail.run_id`): `ruleOfDetail` gives the history the rule of such a row.
// Code of the feature: called only while the hub has work management on.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { type Paged, parsePage, parseRun, type Run } from './automation';

/** The states of an offer (`automation_offer.state`). */
export const OFFER_STATES = ['open', 'taken', 'dismissed', 'lapsed'] as const;
export type OfferState = (typeof OFFER_STATES)[number];

/** The answers a person gives an open offer. */
export type OfferAnswer = 'taken' | 'dismissed';

/** How many runs the task page shows (calm pages C3): the full list is its sub-page. */
export const TASK_RUNS_SHOWN = 5;
/** The hub's largest page of the runs of a task (`RUNS_MAX` of `agent_hub.automation.store`): the full list reads in
 *  pages of it. */
export const TASK_RUNS_PAGE = 200;

/** An offer to start an agent on a task (`automation_offer`). */
export interface Offer {
  readonly id: string;
  readonly rule: string;
  readonly run: string;
  readonly task: string;
  /** The person who answers it; null: made to nobody, answered by whoever may write the task. */
  readonly offeredTo: string | null;
  readonly createdAt: string;
  readonly state: OfferState;
  readonly answeredBy: string | null;
  /** When it was answered, or lapsed. */
  readonly answeredAt: string | null;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const isId = (value: unknown): value is string => typeof value === 'string' && UUID_RE.test(value);
const isTime = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const orNull = <T>(value: unknown, check: (item: unknown) => item is T): value is T | null =>
  value === null || check(value);

const out = (): never => {
  throw new HubError('unavailable', 200);
};

/** An offer of an answer; out of form: null. */
export function parseOffer(value: unknown): Offer | null {
  if (!isRecord(value) || !isId(value.offer_id) || !isId(value.rule_id) || !isId(value.run_id)) return null;
  if (!isId(value.task_id) || !orNull(value.offered_to, isId) || !isTime(value.created_at)) return null;
  if (typeof value.state !== 'string' || !(OFFER_STATES as readonly string[]).includes(value.state)) return null;
  if (!orNull(value.answered_by, isId) || !orNull(value.answered_at, isTime)) return null;
  return {
    id: value.offer_id,
    rule: value.rule_id,
    run: value.run_id,
    task: value.task_id,
    offeredTo: value.offered_to,
    createdAt: value.created_at,
    state: value.state as OfferState,
    answeredBy: value.answered_by,
    answeredAt: value.answered_at,
  };
}

/** The answer of `GET /v1/tasks/{task}/offers`; out of form: null. */
export function parseOffers(body: unknown): Paged<Offer> | null {
  return parsePage(body, 'offers', parseOffer);
}

/** The answer of `GET /v1/tasks/{task}/rule-runs`; out of form: null. */
export function parseTaskRuns(body: unknown): Paged<Run> | null {
  return parsePage(body, 'runs', parseRun);
}

// every path is a literal of its route, so the parity check of the routes the web client calls reads it
// (`tests/platform/test_agent_parity.py`)
const seg = encodeURIComponent;

/** One page of the runs on `task`, newest first; a run of another task is an answer out of form. */
export async function readTaskRuns(
  context: Pick<TasksContext, 'client'>,
  task: string,
  limit: number,
  before?: string,
): Promise<Paged<Run>> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (before !== undefined) params.set('before', before);
  const body = await context.client.request('GET', `/v1/tasks/${seg(task)}/rule-runs?${params.toString()}`);
  const page = parseTaskRuns(body) ?? out();
  return page.items.every((run) => run.task === task) ? page : out();
}

/** The newest offer on `task` (module comment: the only one that may be open); null when no rule offered yet. */
export async function readNewestOffer(context: Pick<TasksContext, 'client'>, task: string): Promise<Offer | null> {
  const body = await context.client.request('GET', `/v1/tasks/${seg(task)}/offers?limit=1`);
  const page = parseOffers(body) ?? out();
  const newest = page.items[0] ?? null;
  return newest === null || newest.task === task ? newest : out();
}

/** Answers the offer `offer` on `task`; the hub's answer counts only when it is that offer in the state answered. */
export async function answerOffer(
  context: Pick<TasksContext, 'client'>,
  task: string,
  offer: string,
  answer: OfferAnswer,
): Promise<Offer> {
  const body = await context.client.request('POST', `/v1/tasks/${seg(task)}/offers/${seg(offer)}/answer`, {
    body: { answer },
  });
  const found = isRecord(body) ? parseOffer(body.offer) : null;
  return found !== null && found.id === offer && found.task === task && found.state === answer ? found : out();
}

/** Why an answer was refused: `answered` - the offer was answered or lapsed meanwhile; `forbidden` - it is another
 *  person's to answer, or the reader may no longer write the task; `gone` - the hub finds no such offer or task for this
 *  reader; `failed` - anything else, the hub's answer or none. */
export type OfferRefusal = 'answered' | 'forbidden' | 'gone' | 'failed';

export function offerRefusal(error: unknown): OfferRefusal {
  if (!(error instanceof HubError)) return 'failed';
  if (error.code === 'conflict') return 'answered';
  if (error.code === 'forbidden') return 'forbidden';
  if (error.code === 'not_found') return 'gone';
  return 'failed';
}

/** Whether the reader `me` answers `offer`: an open offer, a reader who may write the task, and the person it was made to
 *  (one made to nobody: any writer). The hub judges again. */
export function mayAnswer(offer: Offer, me: string | null, writer: boolean): boolean {
  if (offer.state !== 'open' || me === null || !writer) return false;
  return offer.offeredTo === null || offer.offeredTo === me;
}

/** The rule whose run made the change of an audit row: the rule a row of the hub names (`detail.rule_id`; a rule is no
 *  person, so its row has no acting person), else null. */
export function ruleOfDetail(detail: Readonly<Record<string, unknown>>, actor: string | null): string | null {
  return actor === null && isId(detail.rule_id) ? detail.rule_id : null;
}
