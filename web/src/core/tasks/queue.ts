// One edit at a time per store and key (ADR-455): the edits of a task's `task.fields` (`editTaskFields`) and of its
// `task.meta` (`editMeta`) each read the current state from the hub and write the full changed set; two quick edits
// of one task would otherwise read the same state and the second would write over the first. Each edit waits for the
// one before (whether it succeeded or failed) and the queue forgets a key once its last edit ended.

const queues = new WeakMap<object, Map<string, Promise<unknown>>>();

/** Runs `edit` after the edits of `key` in `store` queued before it; its result or failure as it came. */
export function queued<T>(store: object, key: string, edit: () => Promise<T>): Promise<T> {
  const running = queues.get(store) ?? new Map<string, Promise<unknown>>();
  queues.set(store, running);
  const before = running.get(key) ?? Promise.resolve();
  const run: Promise<T> = before
    .catch(() => undefined)
    .then(edit)
    .finally(() => {
      if (running.get(key) === run) running.delete(key);
    });
  running.set(key, run);
  return run;
}

/** How many keys of `store` have an edit queued or running (tests). */
export function queuedKeys(store: object): number {
  return queues.get(store)?.size ?? 0;
}
