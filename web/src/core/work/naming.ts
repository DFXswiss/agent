// What the shared parts show of a task's work fields (ADR-906 sections 1, 2 and 12; work package WM-06): its key,
// its status, its type. One place decides it, for every reader, so invariant 16 is implemented once:
//
// - **Key.** `<prefix>-<number>`: the hub's number of the task's current key (`task_row.key`) with the newest
//   verified `topic.key` of its topic. A task without a key - a topic without keys, the switch off, an older hub - and a
//   topic whose prefix the reader has not opened (yet) show the handle `#<number>`, exactly as today. A reader who cannot
//   open the organization's sealed events (`orgSealed`) always sees the handle.
// - **Status.** The name of an own status (`status_id`) from the newest `workflow.profile`; a default status (null),
//   a status the profile does not name and every status for a reader without the organization key: the category in
//   the client's own words (06-web.md section 5.1a: "To do", "Begun", "Completed").
// - **Type.** A built-in type by its built-in name; an own type by its sealed name, and for a reader without the
//   organization key - or while its name is not read - by the built-in label of its level. Its icon is the hub's code.
import type { TaskRow } from '../store/slices/tasks';
import { rowStatus } from '../tasks/filters';
import {
  BUILT_IN_LEVEL,
  type BuiltInType,
  type Category,
  type IconCode,
  isIconCode,
  isIssueType,
  isLevel,
  LEVEL_TYPE,
  type Level,
} from './codes';
import type { WorkNames } from './names';
import type { OwnType } from '../store/slices/work';

/** The work fields of a row (WM-02, WM-03): present only while the hub serves work management. */
export interface WorkRow extends TaskRow {
  readonly status_id?: string | null;
  /** The resolution of a completed task (null: the built-in one; WM-02). */
  readonly resolution_id?: string | null;
  readonly issue_type?: string;
  readonly type_id?: string | null;
  readonly parent_id?: string | null;
  readonly epic_id?: string | null;
  readonly color?: string | null;
  readonly key?: { readonly topic_id: string; readonly number: number } | null;
}

/** What names a task before its title. */
export type TaskLabel =
  | { readonly kind: 'key'; readonly text: string; readonly prefix: string; readonly number: number }
  | { readonly kind: 'handle'; readonly text: string }
  | { readonly kind: 'none' };

const NONE: TaskLabel = { kind: 'none' };

/** The key or handle of `row` for this reader (module comment). */
export function taskLabel(row: WorkRow, names: WorkNames | null): TaskLabel {
  const key = row.key;
  if (names !== null && key != null && Number.isSafeInteger(key.number) && key.number > 0) {
    const prefix = names.keys.get(key.topic_id)?.key;
    if (prefix !== undefined) return { kind: 'key', text: `${prefix}-${key.number}`, prefix, number: key.number };
  }
  return typeof row.number === 'number' ? { kind: 'handle', text: `#${row.number}` } : NONE;
}

/** The category of a row's status (an older hub's row derives it from its state, as the base does: `rowStatus`
 *  answers one of the three codes only). */
export const rowCategory = (row: TaskRow): Category => rowStatus(row) as Category;

/** What the lozenge of a row shows: its category and the name of its own status, null for the category's words. */
export interface StatusLabel {
  readonly category: Category;
  readonly name: string | null;
}

/** The status of `row` for this reader (module comment); `names` null: a reader without the organization key. */
export function statusLabel(row: WorkRow, names: WorkNames | null): StatusLabel {
  const category = rowCategory(row);
  const id = row.status_id;
  const name = names !== null && typeof id === 'string' ? (names.statuses.get(id) ?? null) : null;
  return { category, name };
}

/** What the type icon of a row shows. */
export interface TypeLabel {
  /** The icon code to draw (the built-in type's own, or the own type's). */
  readonly icon: IconCode;
  /** The built-in type whose name the label says when `name` is null. */
  readonly builtIn: BuiltInType;
  /** The sealed name of an own type, null for a built-in type and where it is not shown (module comment). */
  readonly name: string | null;
  /** The colour name of an own type, null for none. */
  readonly color: string | null;
  readonly level: Level;
}

/** The type of `row` (`task` for a row that names none); `own` is the row's own type as the hub holds it. */
export function typeLabel(row: WorkRow, own: OwnType | null, names: WorkNames | null): TypeLabel {
  const type = isIssueType(row.issue_type) ? row.issue_type : 'task';
  if (type !== 'custom') {
    return { icon: type, builtIn: type, name: null, color: null, level: BUILT_IN_LEVEL[type] };
  }
  const level: Level = own !== null && isLevel(own.level) ? own.level : 'standard';
  const builtIn = LEVEL_TYPE[level];
  // the own type's icon is a hub code, not sealed: every reader who has it read sees it (invariant 16)
  const icon: IconCode = own !== null && isIconCode(own.icon) ? own.icon : builtIn;
  const name = names !== null && typeof row.type_id === 'string' ? (names.types.get(row.type_id) ?? null) : null;
  return { icon, builtIn, name, color: own?.color ?? null, level };
}

/** The own type a row names (`custom` with `type_id`), null for a built-in type or a row without one (WM-08). */
export function ownTypeId(row: TaskRow): string | null {
  const work = row as WorkRow;
  return work.issue_type === 'custom' && typeof work.type_id === 'string' ? work.type_id : null;
}

/** Whether a row carries the work fields (the hub serves work management and answered them). */
export const hasWorkFields = (row: TaskRow): row is WorkRow =>
  (row as WorkRow).issue_type !== undefined || (row as WorkRow).key !== undefined;
