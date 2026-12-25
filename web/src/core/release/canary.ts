// The canary task of a production release (ADR-1821 section 13): one ordinary task of the approving person with a fixed
// instruction, created with `POST /v1/tasks` and `release_request` once the hub stored the person's approval. It waits
// without a device until the rollout names one, and proves there that a task still makes a signed commit.
//
// Never a second one: a click while a creation runs joins it; after an answer that may be lost the prepared task is
// kept and sent again unchanged, so the hub answers the task it created (`replayed`); and the hub takes one canary per
// request, so its refusal `exists` says that the canary is there. After a reload the hub names the requests that have
// one (`releaseApproval.ts` `CanaryFacts`). Nothing here reads or changes an approval.
import { mergeErrorReason } from '../merges/api';
import type { TasksContext } from '../tasks/pull';
import { answerInDoubt, type PreparedTask, prepareTask, sendErrorCode, sendTask } from '../tasks/send';
import type { Store } from '../store/store';
import { RELEASE_REPOSITORY } from './releaseText';

/** The branch the canary commits on; the hub reads its head (`agent_hub.release.facts.CANARY_BRANCH`). */
export const CANARY_BRANCH = 'release-canary';
export const CANARY_TITLE = 'Release canary';
/** The fixed instruction (ADR-1821 section 13), in the language of the platform's agents. */
export const CANARY_PROMPT = [
  `This is the canary task of a production release of ${RELEASE_REPOSITORY} (ADR-1821 section 13).`,
  'It proves that this device still makes a signed commit. Do exactly these steps, each once, and nothing else:',
  `1. Check out the branch \`${CANARY_BRANCH}\` of ${RELEASE_REPOSITORY}; when it does not exist, create it from \`main\` first.`,
  '2. Make one empty signed commit on that branch (`github.commit` with `allow_empty: true`, message `Release canary.`).',
  '3. Push it to that branch (`github.push`).',
  "4. Look at GitHub's verification of the commit in the answer of the push and say whether it is verified.",
  'Then the task is done. Change no file, open no pull request, run no test and start no subagent.',
  'When a step fails, say which one and why, and end.',
].join('\n');

/** The refusal of a request that has its canary already. */
const EXISTS = 'exists';

/** A canary that was not created: the catalog code and the hub's reason. */
export class CanaryFailed extends Error {
  readonly code: string;
  readonly reason: string | null;

  constructor(code: string, reason: string | null) {
    super(code);
    this.name = 'CanaryFailed';
    this.code = code;
    this.reason = reason;
  }
}

interface Creation {
  /** Kept only after an answer that may be lost: the next try sends exactly these bytes. */
  prepared: PreparedTask | null;
  running: Promise<void> | null;
}

/** The creations of one sign-in by request ID (a sign-out starts anew). */
const creations = new WeakMap<Store, { readonly generation: number; readonly byRequest: Map<string, Creation> }>();

function creationOf(store: Store, requestId: string): Creation {
  let kept = creations.get(store);
  if (kept?.generation !== store.generation) {
    kept = { generation: store.generation, byRequest: new Map() };
    creations.set(store, kept);
  }
  const found = kept.byRequest.get(requestId) ?? { prepared: null, running: null };
  kept.byRequest.set(requestId, found);
  return found;
}

export interface CanaryInput {
  readonly org: string;
  readonly wg: string;
  readonly requestId: string;
}

async function create(context: TasksContext, creation: Creation, input: CanaryInput): Promise<void> {
  let posted = false;
  try {
    creation.prepared ??= await prepareTask(context, {
      org: input.org,
      wg: input.wg,
      prompt: CANARY_PROMPT,
      title: CANARY_TITLE,
      releaseRequest: input.requestId,
    });
    await sendTask(context, creation.prepared, { onPosting: () => (posted = true) });
  } catch (caught) {
    const reason = mergeErrorReason(caught);
    if (reason === EXISTS) return;
    // a refusal created nothing: the next try seals a new task, for example under a new workgroup key
    if (!answerInDoubt(caught, posted)) creation.prepared = null;
    throw new CanaryFailed(sendErrorCode(caught), reason);
  }
}

/** Creates the canary of the release request `requestId`; settles once the hub has it, rejects with `CanaryFailed`. */
export function createCanary(context: TasksContext, input: CanaryInput): Promise<void> {
  const creation = creationOf(context.store, input.requestId);
  creation.running ??= create(context, creation, input).finally(() => {
    creation.running = null;
  });
  return creation.running;
}
