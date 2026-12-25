// "Create" from everywhere (ADR-906 section 10; work package WM-18): the one capture form (`CaptureForm.tsx`), opened
// from the header and preset from where the person is, with the new fields type and parent (ADR-906 section 2).
//
// - **The preset.** On a workgroup's pages (`/o/:org/w/:wg…`) its workgroup; on a topic's pages
//   (`/o/:org/topics/:topic…`) its topic; on a task's pages (`/o/:org/t/:task…`) the workgroup and the topic of that
//   task, when the store holds its row; on the task overview with a topic's filter (`?topic=`) that topic. The parent is
//   never preset: a child is added by choice, as the person chooses it (D-906-11 has no case here). A workgroup the
//   person may not write is no preset (the form offers the writable ones only).
// - **Type and parent.** The hub's `POST /v1/tasks` takes neither (WM-03): the task is captured as before and its type
//   and parent follow in one `PUT /v1/tasks/{task}/fields`, which judges them together (`settle` of
//   `agent_hub.workitems.task_fields`). A Task without a parent writes nothing more. The parent is a task of the chosen
//   workgroup one level above the chosen type (a tree lives in one workgroup, invariant 3); a sub-task always has one
//   and takes its parent's topic; an epic has none.
// - **Dates** (WM-22). The start and the due date follow in the same write; the form sends none while the start would
//   be after the due date (the hub refuses that, `task_dates_order`), and says so.
// - **Sprint and story points** (WM-21). The sprint (one of the open sprints of the chosen topic's Scrum boards; none
//   for an epic, and a sub-task takes its parent's) and the points (a whole number from 0 to 999) follow in the same
//   write; the form sends no points it would refuse, and says so.
import { isUuid7 } from '../encoding/ids';
import type { OwnType } from '../store/slices/work';
import type { StoreState } from '../store/store';
import type { WorkFields } from '../tasks/tickets';
import { BUILT_IN_LEVEL, isIssueType, isLevel, type Level } from './codes';
import type { Offered } from './offer';

/** Where the form starts (module comment); null for a field it leaves as before. */
export interface CapturePreset {
  readonly wg: string | null;
  readonly topic: string | null;
}

export const NO_PRESET: CapturePreset = { wg: null, topic: null };

/** The preset of the page at `pathname` with the query `search` in the organization `org` (module comment). */
export function capturePreset(state: StoreState, org: string, pathname: string, search: string): CapturePreset {
  const parts = pathname.split('/').map((part) => {
    try {
      return decodeURIComponent(part);
    } catch {
      return '';
    }
  });
  // ['', 'o', org, area, id, …]
  if (parts[1] !== 'o' || parts[2] !== org) return NO_PRESET;
  const [area, id] = [parts[3], parts[4] ?? ''];
  if (area === 'w' && isUuid7(id)) return { wg: id, topic: null };
  if (area === 'topics' && isUuid7(id)) return { wg: null, topic: id };
  if (area === 't') {
    const row = state.tasks.tasks[id];
    return row === undefined || row.org_id !== org ? NO_PRESET : { wg: row.wg_id, topic: row.topic_id ?? null };
  }
  if (area === 'tasks') {
    const topic = new URLSearchParams(search).get('topic') ?? '';
    return isUuid7(topic) ? { wg: null, topic } : NO_PRESET;
  }
  return NO_PRESET;
}

/** The writable workgroups with the preset one first (unchanged when it is none of them). */
export function presetFirst(wgs: readonly string[], wg: string | null): string[] {
  return wg !== null && wgs.includes(wg) ? [wg, ...wgs.filter((item) => item !== wg)] : [...wgs];
}

/** The type a captured task has unless the person chooses another: a Task (the hub's default). */
export const TASK_TYPE: Offered = { issue_type: 'task', type_id: null };

/** The level of an offered type (an own type not read yet counts as standard, as everywhere). */
export function offeredLevel(item: Offered, own: Readonly<Record<string, OwnType>>): Level {
  if (!isIssueType(item.issue_type)) return 'standard';
  if (item.issue_type !== 'custom') return BUILT_IN_LEVEL[item.issue_type];
  const type = item.type_id === null ? undefined : own[item.type_id];
  return type !== undefined && isLevel(type.level) ? type.level : 'standard';
}

/** The hub fields that follow the capture: the type unless it is a Task, the parent when one is chosen, the start and
 *  the due date where the form names them (WM-22; days `YYYY-MM-DD`), and the sprint and the story points where it names
 *  them (WM-21); empty for a Task without a parent, dates, sprint and points (nothing more is written). */
export function captureFields(
  type: Offered,
  parent: string | null,
  dates: { readonly start: string | null; readonly due: string | null } = { start: null, due: null },
  plan: { readonly sprint: string | null; readonly points: number | null } = { sprint: null, points: null },
): WorkFields {
  const typed: WorkFields =
    type.issue_type === 'task' && type.type_id === null
      ? {}
      : type.type_id === null
        ? { issue_type: type.issue_type }
        : { issue_type: 'custom', type_id: type.type_id };
  return {
    ...typed,
    ...(parent !== null && { parent_id: parent }),
    ...(dates.start !== null && { start_date: dates.start }),
    ...(dates.due !== null && { due_date: dates.due }),
    ...(plan.sprint !== null && { sprint_id: plan.sprint }),
    ...(plan.points !== null && { points: plan.points }),
  };
}

/** The key of an offered type in a choice. */
export const offeredKey = (item: Offered): string => `${item.issue_type} ${item.type_id ?? ''}`;
