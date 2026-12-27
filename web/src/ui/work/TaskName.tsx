// The one shared part that names a task (ADR-906 section 2, "Keys everywhere"; section 10; work package WM-06): its key
// before its title - `<prefix>-<number>`, or the handle `#<number>` where its topic has no keys - wherever the web client
// names a task. The base has no one place that names a task (the title and `#<number>` are rendered where they are
// needed), so every such place asks this module: a place that renders the title renders `TaskKey` before it - inside the
// title's link, so the key is the link to the task where the title is -, a place that names the task in a sentence of
// its catalog takes the words of `useKeyedText` or `keyedWords`. A key in a sealed text is `KeyText.tsx`.
//
// While the hub has work management off - or for an older hub - every place looks and behaves exactly as before
// (invariant 11). What a reader who cannot open the organization's sealed events sees instead of a key is the handle
// (invariant 16; `taskLabel` of `core/work/naming.ts`, the one place that decides it).
import { useCallback } from 'react';
import type { TaskRow } from '../../core/store/slices/tasks';
import type { StoreState } from '../../core/store/store';
import { type TaskLabel, taskLabel } from '../../core/work/naming';
import { useStore } from '../hooks/useStore';
import { useAppEnvOrNull } from '../shell/context';
import { useWorkNames, useWorkOn } from './hooks';

/** The key or handle of `row` for this reader; null while work management is off. */
export function useTaskLabel(row: TaskRow): TaskLabel | null {
  const on = useWorkOn();
  const names = useWorkNames(row.org_id);
  return on ? taskLabel(row, names) : null;
}

/**
 * The key or handle of the rows of `org` as one function, for a place that names tasks in a text (a picker's options,
 * a list of links, the start tree): null while work management is off.
 */
export function useLabeler(org: string): (row: TaskRow) => TaskLabel | null {
  const on = useWorkOn();
  const names = useWorkNames(org);
  return useCallback((row: TaskRow) => (on ? taskLabel(row, names) : null), [on, names]);
}

/**
 * A task in words with its key before the title while work management is on and the task has a key; `numbered` -
 * the place's own words, with the handle where it names one - otherwise, as before.
 */
export function keyedWords(label: TaskLabel | null, title: string, numbered: string): string {
  return label !== null && label.kind === 'key' ? `${label.text} ${title}` : numbered;
}

const KEY = 'shrink-0 whitespace-nowrap font-semibold text-theme-text-muted';

/**
 * The key or handle of a task, before its title (module comment), followed by a space; nothing while work management
 * is off or the task has neither (a row of a hub before numbers).
 */
export function TaskKey({
  row,
  className = KEY,
  testId = 'work.key',
}: {
  readonly row: TaskRow;
  readonly className?: string;
  readonly testId?: string;
}) {
  const label = useTaskLabel(row);
  if (label === null || label.kind === 'none') return null;
  return (
    <>
      <span className={className} data-testid={testId} data-kind={label.kind}>
        {label.text}
      </span>{' '}
    </>
  );
}

const noRow = (): null => null;

/** `text` with the key or handle before it, where there is one. */
export const labelled = (label: TaskLabel | null, text: string): string =>
  label === null || label.kind === 'none' ? text : `${label.text} ${text}`;

/** The key or handle of the task `task` the store holds a row of; null while off or while the store holds none. */
export function useStoredLabel(task: string): TaskLabel | null {
  const env = useAppEnvOrNull();
  const on = useWorkOn();
  const row = useStore(on ? (state: StoreState) => state.tasks.tasks[task] ?? null : noRow, env?.app.store);
  const names = useWorkNames(row?.org_id ?? '');
  return row === null ? null : taskLabel(row, names);
}

/**
 * `text` - the title of the task `task` as a place shows it - with the key or handle before it, for a place that names
 * the task inside a sentence of its catalog (a place that holds the task's ID, not its row); `text` alone while work
 * management is off or the store holds no row of the task.
 */
export function useKeyedText(task: string, text: string): string {
  return labelled(useStoredLabel(task), text);
}
