// The hub's codes that the shared parts of work management draw (ADR-906 sections 1, 2 and 10; work package WM-06).
// Each list is the closed list of `contracts/common.json`, which the hub holds as well; `tests/core/work/codes.test.ts`
// keeps them equal, and `tests/ui/work/icons.test.tsx` fails for a code without a drawing.

/** The categories of a status: the three status codes of a task (ADR-107; ADR-906 section 1). */
export const CATEGORIES = ['todo', 'inProgress', 'completed'] as const;
export type Category = (typeof CATEGORIES)[number];

/** The built-in issue types and `custom` (`issue_type`). */
export const ISSUE_TYPES = ['epic', 'story', 'task', 'bug', 'subtask', 'custom'] as const;
export type IssueType = (typeof ISSUE_TYPES)[number];
export type BuiltInType = Exclude<IssueType, 'custom'>;

/** The levels of an issue type (`issue_level`). */
export const LEVELS = ['epic', 'standard', 'subtask'] as const;
export type Level = (typeof LEVELS)[number];

/** The level of each built-in type (ADR-906 section 2). */
export const BUILT_IN_LEVEL: Readonly<Record<BuiltInType, Level>> = {
  epic: 'epic',
  story: 'standard',
  task: 'standard',
  bug: 'standard',
  subtask: 'subtask',
};

/** The built-in type that names a level (invariant 16: an own type is shown by the built-in label of its level). */
export const LEVEL_TYPE: Readonly<Record<Level, BuiltInType>> = { epic: 'epic', standard: 'task', subtask: 'subtask' };

/** The closed list of icon codes an issue type takes (`issue_icon`; `agent_hub.workitems.codes.ICONS`). */
export const ICONS = [
  'epic',
  'story',
  'task',
  'bug',
  'subtask',
  'feature',
  'improvement',
  'spike',
  'research',
  'incident',
  'risk',
  'question',
  'chore',
  'test',
  'documentation',
  'design',
] as const;
export type IconCode = (typeof ICONS)[number];

/** The eight colour names of labels, epics and own types (`label_color`, ADR-455 section 3). */
export const COLORS = ['gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink'] as const;
export type ColorName = (typeof COLORS)[number];

/** The urgencies of a task (`task_urgency`, ADR-107): one priority icon each. */
export const URGENCIES = ['low', 'normal', 'high', 'urgent'] as const;
export type UrgencyCode = (typeof URGENCIES)[number];

const member =
  <T extends string>(list: readonly T[]) =>
  (value: unknown): value is T =>
    typeof value === 'string' && (list as readonly string[]).includes(value);

export const isCategory = member(CATEGORIES);
export const isIssueType = member(ISSUE_TYPES);
export const isLevel = member(LEVELS);
export const isIconCode = member(ICONS);
export const isColorName = member(COLORS);
export const isUrgencyCode = member(URGENCIES);
