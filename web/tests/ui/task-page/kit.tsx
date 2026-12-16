// Shared set-up of the tests of the task page in two columns (WM-08): the world of the shared parts (`work/world.tsx`)
// with a task in the store, its sealed title, the organization's sealed names, a person's name, and a held answer of
// the hub that a test lets go.
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { names, putSealed, sealed } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import type { WorkWorld } from '../work/world';
import { names as orgNames } from '../org-world';

export const TASK = '0190f000-0000-7000-8000-00000000a001';

let seq = 1000;

/** The sealed title of `task`. */
export function titled(t: WorkWorld, task: string, title: string): void {
  seq += 1;
  const event = sealed(t.wg, seq, 'task.meta', 'unused', { title });
  putSealed(t.store, t.wg, [{ ...event, header: { ...event.header!, task, author: t.me.id } }]);
}

/** A task of the world's workgroup in the store, with its title. */
export function stored(t: WorkWorld, fields: Record<string, unknown> = {}, title = 'Fix the login'): TaskRow {
  const row = taskRow(t, { task_id: TASK, number: 9, status: 'todo', urgency: 'normal', ...fields }) as TaskRow;
  putTasks(t.store, [row]);
  titled(t, row.task_id, title);
  return row;
}

/** The organization's sealed names (key prefix SEC of `TOPIC`, an own type, a status) and the people's names. */
export function named(t: WorkWorld): void {
  orgNames(t as never, { [t.me.id]: 'Ada Lovelace' }, { [t.wg]: 'Research' });
  // after the people's names, which take the first places of the organization's scope
  putSealed(
    t.store,
    t.org,
    names(t.org).map((entry) => ({ ...entry, scopeSeq: entry.scopeSeq + 100 })),
  );
}

/** A reader who cannot open the organization's sealed events (invariant 16): no verified log of the organization. */
export function withoutOrgKey(t: WorkWorld): void {
  t.store.update('orgs', (orgs) => {
    const { [t.org]: _gone, ...rest } = orgs.byId;
    return { ...orgs, byId: rest };
  });
}

/** A promise the test resolves or rejects: a held answer of the hub. */
export function held<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
