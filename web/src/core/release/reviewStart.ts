// Starts a review of a release (`reviews.ts`): one ordinary task of the person with the fixed order (`reviewOrder.ts`),
// created with `POST /v1/tasks` and `release_review`, whose values are the hub's own of the answer the page shows. The
// hub checks the person's release grant and the head again.
//
// Never a second one, as for the canary (`canary.ts`): a click while a start runs joins it; after an answer that may be
// lost the prepared task is kept and sent again unchanged, so the hub answers the task it created; and the hub takes one
// running review per kind and head, so its refusal `exists` says that it runs already.
import { mergeErrorReason } from '../merges/api';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { answerInDoubt, type PreparedTask, prepareTask, sendErrorCode, sendTask } from '../tasks/send';
import { type OrderFacts, reviewOrder, reviewTitle } from './reviewOrder';
import type { ReleaseReview, ReleaseReviews } from './reviews';

/** The refusal of a review that runs already. */
const EXISTS = 'exists';

/** A review that was not started: the catalog code and the hub's reason. */
export class ReviewFailed extends Error {
  readonly code: string;
  readonly reason: string | null;

  constructor(code: string, reason: string | null) {
    super(code);
    this.name = 'ReviewFailed';
    this.code = code;
    this.reason = reason;
  }
}

/** Where and with which commits a review starts. */
export interface ReviewTarget {
  readonly wg: string;
  readonly baseSha: string;
  /** The earlier run the review adds to. */
  readonly buildsOn: OrderFacts['buildsOn'];
}

/** The target of a start the hub offers now, null when it offers none: the first workgroup it names, the commit of
 *  `main` it knows, and the earlier run with its task. */
export function startTarget(answer: ReleaseReviews, review: ReleaseReview): ReviewTarget | null {
  const [wg] = answer.start_in;
  if (!answer.open || !review.can_start || wg === undefined || answer.base_sha === null) return null;
  const target = { wg, baseSha: answer.base_sha };
  if (review.builds_on === null) return { ...target, buildsOn: null };
  const { task_id: taskId, head_sha: headSha } = review.builds_on;
  return taskId === null ? null : { ...target, buildsOn: { taskId, headSha } };
}

interface Start {
  /** Kept only after an answer that may be lost: the next try sends exactly these bytes. */
  prepared: PreparedTask | null;
  running: Promise<void> | null;
}

/** The starts of one sign-in by organization, pull request, kind and head (a sign-out starts anew). */
const starts = new WeakMap<Store, { readonly generation: number; readonly byReview: Map<string, Start> }>();

function startOf(store: Store, key: string): Start {
  let kept = starts.get(store);
  if (kept?.generation !== store.generation) {
    kept = { generation: store.generation, byReview: new Map() };
    starts.set(store, kept);
  }
  const found = kept.byReview.get(key) ?? { prepared: null, running: null };
  kept.byReview.set(key, found);
  return found;
}

export interface ReviewInput {
  readonly org: string;
  readonly target: ReviewTarget;
  readonly answer: ReleaseReviews;
  readonly review: ReleaseReview;
}

async function send(context: TasksContext, start: Start, input: ReviewInput): Promise<void> {
  const { answer, review, target } = input;
  const facts: OrderFacts = {
    repo: answer.repo,
    number: answer.number,
    baseSha: target.baseSha,
    headSha: answer.head_sha,
    fromSha: review.from_sha,
    buildsOn: target.buildsOn,
  };
  // the hub names the task of a lost answer: it exists, so sending it again would start nothing new
  if (start.prepared !== null && start.prepared.taskId === review.task?.id) start.prepared = null;
  let posted = false;
  try {
    start.prepared ??= await prepareTask(context, {
      org: input.org,
      wg: target.wg,
      prompt: reviewOrder(review.type, facts),
      title: reviewTitle(review.type, facts),
      releaseReview: {
        repo: answer.repo,
        number: answer.number,
        type: review.type,
        head_sha: answer.head_sha,
        base_sha: target.baseSha,
        from_sha: review.from_sha,
        builds_on: target.buildsOn?.taskId ?? null,
      },
    });
    await sendTask(context, start.prepared, { onPosting: () => (posted = true) });
    // the hub has it: a later start of the same review, for example after an aborted run, is a new task
    start.prepared = null;
  } catch (caught) {
    const reason = mergeErrorReason(caught);
    // a refusal created nothing: the next try seals a new task, for example from newer values of the hub
    if (!answerInDoubt(caught, posted)) start.prepared = null;
    if (reason !== EXISTS) throw new ReviewFailed(sendErrorCode(caught), reason);
  }
}

/** Starts the review of `input`; settles once the hub has it, rejects with `ReviewFailed`. */
export function startReview(context: TasksContext, input: ReviewInput): Promise<void> {
  const { answer, review } = input;
  const start = startOf(
    context.store,
    `${input.org} ${answer.repo}#${answer.number} ${review.type} ${answer.head_sha}`,
  );
  start.running ??= send(context, start, input).finally(() => {
    start.running = null;
  });
  return start.running;
}
