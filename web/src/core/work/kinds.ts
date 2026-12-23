// The event kinds of a feature in the web client (ADR-906 section 11 and section 12, invariant 10). The hub refuses
// a read that names a kind of a feature that is off in its environment exactly like a read that names a kind it does
// not have (`400 request_invalid`, `agent_hub.events.routes.parse_kinds`). So the client names such a kind in the
// `kinds` of a read only while the hub publishes the feature as on (`core/work/features.ts`): off, absent from the
// hub's configuration (an older hub) or before the configuration is read, the kind is left out.
//
// `KIND_FEATURES` is the one place of the web client that gives a kind its feature. It mirrors `KIND_FEATURES` of
// `agent_hub.features` through `contracts/vectors/features/kinds.json`, which both are tested against; the package
// whose scope names a sealed event kind adds its row in both.
//
// Who must ask: every read that names a list of kinds which can hold a kind of a feature - today the pull after
// `resync` (`core/net/live.ts`, every non-bulk kind). A read of one feature's own kinds is sent only by code of that
// feature, which runs only while the feature is on (`core/work/features.ts`); a test keeps every other module of the
// client from naming such a kind (`tests/core/work/kinds.test.ts`).
import type { PlatformConfig } from '../config/check';
import { AUTO_FIX_CONFLICTS, featureOn, MILESTONES, TASK_TODOS, WORK_MANAGEMENT } from './features';

/** The chat line of the hub's order "fix merge conflicts" (ADR-1088 section 10): other modules name it by this
 *  constant, never by its text. */
export const PR_FIX_INSTRUCTION = 'pr.fix_instruction';
/** The title and goal of a milestone (ADR-1049 section 2): the code of milestones names the kind through this. */
export const MILESTONE_PROFILE = 'milestone.profile';
/** The text of one checklist item of a milestone (ADR-1049 section 2). */
export const MILESTONE_ITEM = 'milestone.item';
/** The name and goal of a sprint (ADR-906 section 4): a notification of a sprint's start and end names it. */
export const SPRINT_PROFILE = 'sprint.profile';
/** The note of a work log (ADR-906 section 9; WM-16b): `ref` the log's ID. */
export const TASK_WORKLOG = 'task.worklog';
/** The text of a to-do a person adds to a task (pull-request-records.md): `ref` the to-do's ID. */
export const TASK_TODO = 'task.todo';

/** The sealed event kinds that belong to a feature: the kind and its feature. */
export const KIND_FEATURES: Readonly<Record<string, string>> = {
  [PR_FIX_INSTRUCTION]: AUTO_FIX_CONFLICTS,
  // a saved filter (ADR-906 section 6)
  'filter.profile': WORK_MANAGEMENT,
  // the names of a workflow with its statuses and transitions and of a resolution (ADR-906 section 1)
  'workflow.profile': WORK_MANAGEMENT,
  'resolution.profile': WORK_MANAGEMENT,
  // the name of an own issue type and the key prefix of a topic (ADR-906 section 2)
  'type.profile': WORK_MANAGEMENT,
  'topic.key': WORK_MANAGEMENT,
  // the names of a board and its columns and its quick filters (ADR-906 section 3)
  'board.profile': WORK_MANAGEMENT,
  // the title and goal of a milestone and its checklist texts (ADR-1049 section 2)
  [MILESTONE_PROFILE]: MILESTONES,
  [MILESTONE_ITEM]: MILESTONES,
  // the note of a work log (ADR-906 section 9)
  [TASK_WORKLOG]: WORK_MANAGEMENT,
  // the text of a to-do of a task (pull-request-records.md)
  [TASK_TODO]: TASK_TODOS,
  // the name and goal of a sprint (ADR-906 section 4)
  [SPRINT_PROFILE]: WORK_MANAGEMENT,
  // the name and description of an automation rule (ADR-906 section 8)
  'rule.profile': WORK_MANAGEMENT,
};

/** Whether the hub with this configuration takes and answers events of `kind`. */
export function kindServed(config: PlatformConfig | null, kind: string): boolean {
  return !Object.hasOwn(KIND_FEATURES, kind) || featureOn(config, KIND_FEATURES[kind]!);
}

/** `kinds` without the kinds of a feature the hub with this configuration has switched off, in the same order. */
export function servedKinds(config: PlatformConfig | null, kinds: readonly string[]): string[] {
  return kinds.filter((kind) => kindServed(config, kind));
}
