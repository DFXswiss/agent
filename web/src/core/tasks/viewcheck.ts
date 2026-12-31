// The contract of a saved view's body (`body_view_profile` and `view_filters` of contracts/events/objects.json,
// ADR-455 section 6) – the twin of the agent tool's `viewcheck.py`, so both clients decide alike which body may be
// written and which stored body a change may build on:
//
// - `viewBodyProblem` names the first key of a body the contract refuses (null when it fits whole). The web never seals
//   a body with a problem (`views.ts` `checkedBody`: `request_invalid`), and never builds a new version on a stored
//   newest body with one (`view_locked`): a key a newer client wrote, a flag of another type or an unknown grouping
//   would be dropped or resealed unchecked – the tool's `newest_views` locks such a view the same way.
import { isUuid7 } from '../encoding/ids';
import { isRecord } from '../registry';
import { TASK_STATES } from './countdown';
import { codePoints, isDate } from './fields';
import { GITHUB_ORG_RE, GITHUB_REPO_RE, STATUSES, URGENCIES } from './tickets';

/** `view_filters.overview`: the five overviews of the open tasks or one of their finer situations (HOT-53). */
const OVERVIEWS = [
  'working',
  'pending',
  'unknown',
  'waiting',
  'no_agent',
  'answer',
  'person',
  'merge',
  'decision',
  'stuck',
  'paused',
  'pull',
  'result',
  'todo',
];
const BUILT_IN = [
  'number',
  'title',
  'status',
  'urgency',
  'assignee',
  'topic',
  'github_org',
  'github_repo',
  'labels',
  'workgroup',
  'created',
  'activity',
];
const GROUPS = ['topic', 'labels', 'status', 'urgency', 'assignee'];
const GROUP_KEYS: readonly string[] = [...STATUSES, ...URGENCIES, 'none'];
const NUMBER_MAX = Number.MAX_SAFE_INTEGER;
const ID_LISTS = { orgs: 100, workgroups: 100, labels: 20 } as const;
/** `view_filters.fields`: at most this many field filters, so the largest view stays below `max_ct_bytes`. */
const FIELDS_MAX = 20;
/** The options a field has at most (`view_field_filter.options`, as `ticket_field_choice.options`). */
const OPTIONS_MAX = 50;
/** A field filter's text: 1-200 characters on one line, as the title search (`view_field_filter.text`). */
const TEXT_MAX = 200;
const COLUMNS_MAX = 100;
const COLLAPSED_MAX = 200;
const WIDTH_MIN = 20;
const WIDTH_MAX = 2000;
const BODY_KEYS = new Set([
  'name',
  'shared',
  'mode',
  'filters',
  'columns',
  'sort',
  'widths',
  'deleted',
  'titles',
  'group_by',
  'collapsed',
]);
const REQUIRED = ['name', 'shared', 'mode', 'filters', 'columns', 'sort'];

type Check = (value: unknown) => boolean;

const integer: Check = (value) => Number.isSafeInteger(value) && Math.abs(value as number) <= NUMBER_MAX;
const date: Check = (value) => typeof value === 'string' && isDate(value);
const ids =
  (most: number): Check =>
  (value) =>
    Array.isArray(value) && value.length <= most && value.every(isUuid7);
const idOrNone: Check = (value) => value === 'none' || isUuid7(value);
/** A text of 1 to `most` characters (code points) on one line. */
const line =
  (most: number): Check =>
  (value) =>
    typeof value === 'string' && value.length >= 1 && codePoints(value) <= most && !/[\r\n]/.test(value);
const oneOf =
  (values: readonly unknown[]): Check =>
  (value) =>
    values.includes(value);
const pattern =
  (re: RegExp): Check =>
  (value) =>
    typeof value === 'string' && re.test(value);

/** A column key of the contract (`view_column`): a built-in or `field:<field ID>`. */
export const isViewColumn: Check = (value) =>
  typeof value === 'string' && (BUILT_IN.includes(value) || (value.startsWith('field:') && isUuid7(value.slice(6))));
const isGroupBy: Check = (value) =>
  typeof value === 'string' && (GROUPS.includes(value) || (value.startsWith('field:') && isUuid7(value.slice(6))));

/** Every key of `rule` is one of `checks` and passes it, and there is at least one (`view_field_filter`, the ranges). */
const keyed = (rule: unknown, checks: Readonly<Record<string, Check>>): boolean =>
  isRecord(rule) &&
  Object.keys(rule).length > 0 &&
  Object.entries(rule).every(([key, value]) => Object.hasOwn(checks, key) && checks[key]!(value));

const FIELD_FILTER: Readonly<Record<string, Check>> = {
  min: integer,
  max: integer,
  from: date,
  to: date,
  options: (value) => ids(OPTIONS_MAX)(value) && (value as unknown[]).length > 0,
  bool: oneOf(['yes', 'no', 'empty']),
  text: line(TEXT_MAX),
};
const taskNumber: Check = (value) => integer(value) && (value as number) >= 1;

const FILTER_CHECKS: Readonly<Record<string, Check>> = {
  orgs: ids(ID_LISTS.orgs),
  workgroups: ids(ID_LISTS.workgroups),
  labels: ids(ID_LISTS.labels),
  state: oneOf(TASK_STATES),
  overview: oneOf(OVERVIEWS),
  status: oneOf(STATUSES),
  urgency: oneOf(URGENCIES),
  assignee: idOrNone,
  topic: idOrNone,
  github_org: pattern(GITHUB_ORG_RE),
  github_repo: pattern(GITHUB_REPO_RE),
  fields: (value) =>
    isRecord(value) &&
    Object.keys(value).length <= FIELDS_MAX &&
    Object.entries(value).every(([key, rule]) => isUuid7(key) && keyed(rule, FIELD_FILTER)),
  mine: (value) => typeof value === 'boolean',
  search: line(200),
  title: line(200),
  not_unique: (value) => value === true,
  number: (value) => keyed(value, { min: taskNumber, max: taskNumber }),
  created: (value) => keyed(value, { from: date, to: date }),
  activity: (value) => keyed(value, { from: date, to: date }),
};

/** A map of column keys to values passing `check`, at most `most` entries. */
const byColumn =
  (most: number, check: Check): Check =>
  (value) =>
    isRecord(value) &&
    Object.keys(value).length <= most &&
    Object.entries(value).every(([key, item]) => isViewColumn(key) && check(item));

const BODY_CHECKS: Readonly<Record<string, Check>> = {
  name: line(100),
  shared: (value) => typeof value === 'boolean',
  mode: oneOf(['list', 'table', 'board']),
  columns: (value) =>
    Array.isArray(value) &&
    value.length <= COLUMNS_MAX &&
    new Set(value).size === value.length &&
    value.every(isViewColumn),
  sort: (value) =>
    isRecord(value) &&
    Object.keys(value).length === 2 &&
    isViewColumn(value.column) &&
    (value.direction === 'asc' || value.direction === 'desc'),
  widths: byColumn(
    COLUMNS_MAX,
    (px) => Number.isInteger(px) && (px as number) >= WIDTH_MIN && (px as number) <= WIDTH_MAX,
  ),
  titles: byColumn(COLUMNS_MAX, line(60)),
  deleted: (value) => typeof value === 'boolean',
  group_by: isGroupBy,
  collapsed: (value) =>
    Array.isArray(value) &&
    value.length <= COLLAPSED_MAX &&
    value.every((key) => GROUP_KEYS.includes(key as string) || isUuid7(key)),
};

/** The first key of the filters the contract refuses (`filters` when they are no object); null when they fit. */
function filterProblem(filters: unknown): string | null {
  if (!isRecord(filters)) return 'filters';
  for (const [key, value] of Object.entries(filters)) {
    if (!Object.hasOwn(FILTER_CHECKS, key) || !FILTER_CHECKS[key]!(value)) return `filters.${key}`;
  }
  return null;
}

/** The first key of a view body the contract refuses (null when it fits whole; the tool's `body_problem`). */
export function viewBodyProblem(body: unknown): string | null {
  if (!isRecord(body)) return 'body';
  const missing = REQUIRED.find((key) => !Object.hasOwn(body, key));
  if (missing !== undefined) return missing;
  for (const [key, value] of Object.entries(body)) {
    if (key === 'filters') {
      const problem = filterProblem(value);
      if (problem !== null) return problem;
    } else if (!BODY_KEYS.has(key) || !BODY_CHECKS[key]!(value)) return key;
  }
  return null;
}
