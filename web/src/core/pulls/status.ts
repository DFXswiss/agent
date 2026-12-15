// The state of the pull requests a view shows, read from the hub alone (ADR-1137; ADR-1316 work package P2: hub work
// happens on the hub and nowhere else, ADR-820; twin of `src/agent_platform/pullstate.py`). No device reads a pull
// request any more.
//
// - `checkPulls`: the pull requests a view shows are marked `checking` and queued per organization and workgroup; one
//   batch runs at a time (at most `PULLS_MAX`). A pull request that has a status is not read again unless `force`
//   ("Check again"). A row never queues a pull request whose link the hub knows as merged or closed (`outcome`,
//   contracts/changes/PR-LINKS.md; `ui/pulls/hooks.ts` `usePull`): it is shown with that outcome, and only "Check
//   again" reads it.
// - `readStatuses`: the summary of the organization (`GET /v1/orgs/{org}/pulls/summary`: the core repositories the hub
//   keeps, each with its `read_error`), then the hub's row of each pull request
//   (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, `checks.fromHub`). A pull request of a repository the hub
//   does not keep is the failure `not_kept` (no core repository; the owner's decision D-2 on the others is open), one
//   of a repository GitHub does not let the hub read that repository's `read_error`, one the hub holds no row of
//   `no_row`, a row of another form `response_invalid`; a refusal of the summary is the failure of the whole batch.
// - `mergeable` is computed by GitHub asynchronously: an open pull request whose merge state the hub does not hold as
//   current ("being checked") is read once more after `RECHECK_MS` by itself; after that only "Check again" reads it
//   (which allows one more automatic read).
// - `refreshAfterFix`: after "Conflicts fixed, branch updated" (`fixed.ts`) the pull request is read once more when the
//   read state's head is not yet the merge commit (ADR-084 section 5: followed by a fresh read).
//
// Results that arrive after a sign-out write nothing.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { requestErrorCode } from '../requests/client';
import { fromHub, isHubPull, PULLS_MAX, type PullState } from './checks';
import { pullStatus, type PullStatus, setStatuses, statusKey, unread } from './state';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { type PullRef, pullKey } from './address';

/** The automatic second read of a pull request whose `mergeable` is still unknown. */
export const RECHECK_MS = 10_000;
/** The failure codes of one pull request's read (module comment). */
export const NOT_KEPT = 'not_kept';
export const NO_ROW = 'no_row';
export const RESPONSE_INVALID = 'response_invalid';

/** Where a view's pull requests belong: the organization, the workgroup and, when known, the task. */
export interface StatusTarget {
  readonly org: string;
  readonly wg: string;
  readonly task: string | null;
}

export interface Timer {
  readonly start: (tick: () => void, ms: number) => unknown;
}

const TIMER: Timer = {
  start: (tick, ms) => setTimeout(tick, ms),
};

interface Group {
  readonly org: string;
  readonly wg: string;
  readonly refs: Map<string, PullRef>;
}

interface Queue {
  readonly generation: number;
  readonly groups: Map<string, Group>;
  running: boolean;
  /** Status keys that had their automatic re-check since the last asked read. */
  readonly rechecked: Set<string>;
  /** Merge commits a fresh read was asked for after the fix. */
  readonly fixes: Set<string>;
}

const queues = new WeakMap<Store, Queue>();

function queueOf(store: Store): Queue {
  const known = queues.get(store);
  if (known !== undefined && known.generation === store.generation) return known;
  const queue: Queue = {
    generation: store.generation,
    groups: new Map(),
    running: false,
    rechecked: new Set(),
    fixes: new Set(),
  };
  queues.set(store, queue);
  return queue;
}

/** The `read_error` of every core repository the hub keeps for `org`, by its full name in lower case. */
async function keptRepos(context: TasksContext, org: string): Promise<Map<string, string | null>> {
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/pulls/summary`);
  const repos = isRecord(answer) ? answer.repos : undefined;
  if (!Array.isArray(repos)) throw new HubError(RESPONSE_INVALID, 200);
  const kept = new Map<string, string | null>();
  for (const item of repos) {
    if (!isRecord(item) || typeof item.repo !== 'string') continue; // an alias the hub could not map names nothing
    kept.set(item.repo.toLowerCase(), typeof item.read_error === 'string' ? item.read_error : null);
  }
  return kept;
}

/** The hub's row of `ref` in the view's form, or the failure code of its read (module comment). */
async function readOne(context: TasksContext, org: string, ref: PullRef): Promise<PullState | string> {
  const [owner, name] = ref.repo.split('/') as [string, string];
  const path = `/v1/orgs/${encodeURIComponent(org)}/pulls/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${ref.number}`;
  let row: unknown;
  try {
    row = await context.client.request('GET', path);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return NO_ROW;
    return requestErrorCode(error);
  }
  return isHubPull(row) && row.number === ref.number && row.repo.toLowerCase() === ref.repo.toLowerCase()
    ? fromHub(ref, row)
    : RESPONSE_INVALID;
}

/** The state of `refs` in the organization of `target` from the hub alone, by `pullKey`: a state or a failure code
 * (module comment); a refusal of the summary rejects. */
export async function readStatuses(
  context: TasksContext,
  target: StatusTarget,
  refs: readonly PullRef[],
): Promise<Map<string, PullState | string>> {
  const kept = await keptRepos(context, target.org);
  const states = new Map<string, PullState | string>();
  for (const ref of refs) {
    const repo = ref.repo.toLowerCase();
    const error = kept.get(repo);
    if (!kept.has(repo)) states.set(pullKey(ref), NOT_KEPT);
    else if (error !== null && error !== undefined) states.set(pullKey(ref), error);
    else states.set(pullKey(ref), await readOne(context, target.org, ref));
  }
  return states;
}

/** An open pull request whose `mergeable` GitHub has not computed yet. */
export const beingChecked = (state: PullState): boolean =>
  state.found && state.state === 'open' && !state.merged && state.mergeable === null;

const groupKey = (target: StatusTarget): string => `${target.org} ${target.wg}`;

/** Queues the pull requests of a view (module comment); `recheck` marks the automatic second read. */
export function checkPulls(
  context: TasksContext,
  target: StatusTarget,
  refs: readonly PullRef[],
  options: { readonly force?: boolean; readonly timer?: Timer; readonly recheck?: boolean } = {},
): void {
  const { store } = context;
  const queue = queueOf(store);
  const pulls = store.getState().pulls;
  const fresh = refs.filter((ref) => {
    const status = pullStatus(pulls, target.wg, pullKey(ref));
    return unread(status) || (options.force === true && status!.status !== 'checking');
  });
  if (fresh.length === 0) return;
  const key = groupKey(target);
  const group: Group = queue.groups.get(key) ?? { org: target.org, wg: target.wg, refs: new Map() };
  queue.groups.set(key, group);
  for (const ref of fresh) {
    const id = pullKey(ref);
    group.refs.set(id, ref);
    // an asked read allows one more automatic re-check; the re-check itself does not
    if (options.recheck !== true) queue.rechecked.delete(statusKey(target.wg, id));
  }
  setStatuses(
    store,
    target.wg,
    fresh.map((ref) => [pullKey(ref), { status: 'checking' }]),
  );
  void drain(context, queue, options.timer ?? TIMER);
}

async function drain(context: TasksContext, queue: Queue, timer: Timer): Promise<void> {
  // let the views of the same render queue their pull requests first, so one batch carries them all
  await Promise.resolve();
  if (queue.running) return;
  queue.running = true;
  const { store } = context;
  try {
    for (;;) {
      const next = queue.groups.entries().next();
      if (next.done === true || store.generation !== queue.generation) return;
      const [key, group] = next.value;
      const batch = [...group.refs.entries()].slice(0, PULLS_MAX);
      for (const [id] of batch) group.refs.delete(id);
      if (group.refs.size === 0) queue.groups.delete(key);
      const target = { org: group.org, wg: group.wg, task: null };
      const refs = batch.map(([, ref]) => ref);
      let results: PullStatus[];
      try {
        const states = await readStatuses(context, target, refs);
        const at = context.now();
        results = refs.map((ref): PullStatus => {
          const state = states.get(pullKey(ref))!;
          return typeof state === 'string' ? { status: 'failed', code: state } : { status: 'ready', state, at };
        });
      } catch (error) {
        const code = requestErrorCode(error);
        results = refs.map(() => ({ status: 'failed', code }));
      }
      if (store.generation !== queue.generation) return;
      setStatuses(
        store,
        group.wg,
        refs.map((ref, index) => [pullKey(ref), results[index]!]),
      );
      const again = refs.filter((ref, index) => {
        const result = results[index]!;
        const id = statusKey(group.wg, pullKey(ref));
        const due = result.status === 'ready' && beingChecked(result.state) && !queue.rechecked.has(id);
        if (due) queue.rechecked.add(id);
        return due;
      });
      if (again.length > 0)
        timer.start(() => checkPulls(context, target, again, { force: true, timer, recheck: true }), RECHECK_MS);
    }
  } finally {
    queue.running = false;
  }
}

/** Reads `ref` once more after a fix whose merge commit `commit` the read state does not show yet (module comment). */
export function refreshAfterFix(
  context: TasksContext,
  target: StatusTarget,
  ref: PullRef,
  commit: string,
  timer: Timer = TIMER,
): void {
  const queue = queueOf(context.store);
  const status = pullStatus(context.store.getState().pulls, target.wg, pullKey(ref));
  if (status?.status !== 'ready' || !status.state.found || status.state.head_sha === commit) return;
  const id = `${target.wg} ${commit}`;
  if (queue.fixes.has(id)) return;
  queue.fixes.add(id);
  checkPulls(context, target, [ref], { force: true, timer });
}
