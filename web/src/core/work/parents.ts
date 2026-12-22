// The parent picker of the task page (ADR-906 section 2, "Hierarchy in three levels"; work package WM-08). A parent is
// a task of the same workgroup exactly one level above (epic above a standard task, a standard task above a sub-task;
// an epic has none), so the picker asks the hub for exactly those: the task list of the task's workgroup with the hub
// part of a query that names the types of the level above - the built-in ones and the organization's own types of that
// level - and leaves the task itself out. The hub answers only tasks the reader reads (invariant 2), bounded by pages
// of `PARENT_PAGE`, at most `PARENT_PAGES` of them; the person searches the titles of what was read (titles are sealed:
// the hub cannot search them - D-906-11, case 1) and a number (`12`, `#12`) through the hub's query, and a key through the
// hub's resolution of a key (`core/work/keys.ts`). The hub judges the choice again when it is written (`409 conflict`,
// `hierarchy`), so nothing here decides a hierarchy; it only keeps the picker from offering what the hub would refuse.
import type { OwnType } from '../store/slices/work';
import type { TaskRow } from '../store/slices/tasks';
import { BUILT_IN_LEVEL, type BuiltInType, isIssueType, isLevel, type Level } from './codes';
import { ownTypeId, type WorkRow } from './naming';

/** Tasks one page of candidates reads. */
export const PARENT_PAGE = 50;
/** Pages the picker reads at most ("Search further" adds one at a time). */
export const PARENT_PAGES = 4;

/** The level of a parent of a task of each level (null: an epic has no parent). */
export const PARENT_LEVEL: Readonly<Record<Level, Level | null>> = {
  epic: null,
  standard: 'epic',
  subtask: 'standard',
};

/** The own type `id` among `types`, null for none (no own type, or one not read). */
export const ownOf = (types: Readonly<Record<string, OwnType>>, id: string | null): OwnType | null =>
  id === null ? null : (types[id] ?? null);

/** The level of `row` with the organization's own types `types` (`levelOf`). */
export const levelIn = (row: TaskRow, types: Readonly<Record<string, OwnType>>): Level =>
  levelOf(row, ownOf(types, ownTypeId(row)));

/** The level of `row` (a task without a type is a Task; an own type not read yet counts as standard). */
export function levelOf(row: TaskRow, own: OwnType | null): Level {
  const type = (row as WorkRow).issue_type;
  if (!isIssueType(type)) return 'standard';
  if (type !== 'custom') return BUILT_IN_LEVEL[type];
  return own !== null && isLevel(own.level) ? own.level : 'standard';
}

const BUILT_IN = Object.entries(BUILT_IN_LEVEL) as [BuiltInType, Level][];

/** The hub part of a query: the tasks of `level` other than `task` (every one of them for a task not captured yet, the
 *  capture form's: null), with the number `number` when one is given. */
export function parentQuery(
  task: string | null,
  level: Level,
  own: Readonly<Record<string, OwnType>>,
  number: number | null = null,
): string {
  const builtIn = BUILT_IN.filter(([, at]) => at === level).map(([type]) => type);
  // at most 100 values in one clause (the hub's bound): the organization holds at most 100 own types
  const owned = Object.entries(own)
    .filter(([, type]) => type.level === level)
    .map(([id]) => id)
    .sort();
  const byType = { field: 'type', op: 'in', values: builtIn };
  const ofLevel =
    owned.length === 0
      ? byType
      : {
          or: [
            byType,
            {
              and: [
                { field: 'type', op: '=', value: 'custom' },
                { field: 'own_type', op: 'in', values: owned },
              ],
            },
          ],
        };
  const clauses: unknown[] = task === null ? [ofLevel] : [{ field: 'task', op: '!=', value: task }, ofLevel];
  if (number !== null) clauses.push({ field: 'number', op: '=', value: number });
  // a single clause stands alone (an `and` names two or more)
  return JSON.stringify({ where: clauses.length === 1 ? clauses[0] : { and: clauses } });
}

/** A number the person typed (`12`, `#12`), null for any other text. */
export function typedNumber(text: string): number | null {
  const found = /^#?(\d{1,15})$/.exec(text.trim())?.[1];
  if (found === undefined) return null;
  const number = Number(found);
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

/** A key the person typed (`PAY-12`, `pay-12`): its prefix in upper case and its number; null for any other text. */
export function typedKey(text: string): { readonly prefix: string; readonly number: number } | null {
  const found = /^([A-Za-z][A-Za-z0-9]{0,9})-(\d{1,9})$/.exec(text.trim());
  if (found === null) return null;
  return { prefix: found[1]!.toUpperCase(), number: Number(found[2]) };
}
