// The state of the pull requests a view shows, read from the hub alone (ADR-1137; ADR-1316 work package P2: hub work
// happens on the hub and nowhere else, ADR-820; twin of `src/agent_platform/pullstate.py`). No device reads a pull
// request any more.
//
// - `checkPulls`: the pull requests a view shows are marked `checking` and queued per organization and workgroup; one
//   batch runs at a time (at most `PULLS_MAX`). A pull request that has a status is not read again unless `force`
//   ("Check again"). A row never queues a pull request whose link the hub knows as merged or closed (`outcome`,
//   contracts/changes/PR-LINKS.md; `ui/pulls/hooks.ts` `usePull`): it is shown with that outcome, and only "Check
//   again" reads it.
// - `readStatuses` (`hubState.ts`, re-exported): the summary of the organization (`GET /v1/orgs/{org}/pulls/summary`: the core repositories the hub
//   keeps, each with its `read_error`), then the hub's row of each pull request
//   (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`, `checks.fromHub`). A pull request of a repository the hub
//   keeps no state row of is the failure `not_kept` (that row exists only for the core repositories; of a closed task's
//   link of another repository the hub reads only whether it ended, the first part of decision D-2 of ADR-1316), one
//   of a repository GitHub does not let the hub read that repository's `read_error`, one the hub holds no row of
//   `no_row`, a row of another form `response_invalid`; a refusal of the summary is the failure of the whole batch.
// - `mergeable` is computed by GitHub asynchronously: an open pull request whose merge state the hub does not hold as
//   current ("being checked") is read once more after `RECHECK_MS` by itself; after that only "Check again" reads it
//   (which allows one more automatic read).
// - `refreshAfterFix`: after "Conflicts fixed, branch updated" (`fixed.ts`) the pull request is read once more when the
//   read state's head is not yet the merge commit (ADR-084 section 5: followed by a fresh read).
// - an answer that says something else than the state the hub stored of a link (`view.contradicts`) changes no label, but
//   the hub may have stored another state since the row was loaded: the lists of the workgroup on the screen are read
//   again (`queries.rereadShown`), once for one answer to one stored state, so a hub that stays at its state is not
//   asked over and over.
//
// Results that arrive after a sign-out write nothing.
import { requestErrorCode } from '../requests/client';
import { PULLS_MAX, type PullState } from './checks';
import { readStatuses } from './hubState';
import { rereadShown } from './queries';
import { idOf, pullStatus, type PullStatus, setStatuses, statusKey, unread } from './state';
import type { Store } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { type PullRef, pullKey } from './address';
import { contradicts, endedOf, storedOf } from './view';

export { NO_ROW, NOT_KEPT, readStatuses, RESPONSE_INVALID } from './hubState';

/** The automatic second read of a pull request whose `mergeable` is still unknown. */
export const RECHECK_MS = 10_000;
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
  /** The answers the lists were read again for (module comment): the link, its stored state and what the answer said. */
  readonly contradicted: Set<string>;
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
    contradicted: new Set(),
  };
  queues.set(store, queue);
  return queue;
}

/** An open pull request whose `mergeable` GitHub has not computed yet. */
export const beingChecked = (state: PullState): boolean =>
  state.state === 'open' && !state.merged && state.mergeable === null;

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

/** Whether one of the answers (by `pullKey`) says something else than the hub stored of a link the browser holds, for the
 *  first time (module comment). */
function saysOther(store: Store, queue: Queue, wg: string, results: ReadonlyMap<string, PullStatus>): boolean {
  let found = false;
  for (const link of Object.values(store.getState().pulls.links)) {
    if (link.wg !== wg || link.pull === null) continue;
    const result = results.get(pullKey(link.pull));
    if (result?.status !== 'ready' || !contradicts(result.state, endedOf(link), storedOf(link))) continue;
    const { state, merged } = result.state;
    const said = `${idOf(link)} ${link.state} ${link.stateReason} ${link.outcome} ${state} ${merged}`;
    if (queue.contradicted.has(said)) continue;
    queue.contradicted.add(said);
    found = true;
  }
  return found;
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
      if (saysOther(store, queue, group.wg, new Map(refs.map((ref, index) => [pullKey(ref), results[index]!]))))
        void rereadShown(store, group.wg);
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
  if (status?.status !== 'ready' || status.state.head_sha === commit) return;
  const id = `${target.wg} ${commit}`;
  if (queue.fixes.has(id)) return;
  queue.fixes.add(id);
  checkPulls(context, target, [ref], { force: true, timer });
}
