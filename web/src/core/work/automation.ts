// The automation rules of an organization in the web client (ADR-906 section 8; work package WM-15a): the rules, the
// catalog with its three ready rules and the runs of a rule, read and written through the routes WM-14 built
// (03-api.md section 4.6.15). The hub holds a rule in codes and IDs (`automation_rule`); its name and description are
// the sealed `rule.profile` of the organization (header `ref` = the rule's ID, the newest verified event wins), read to
// the start at every visit of a page that shows them and written through `changeOrgEvent`.
//
// A new rule takes an ID the client chose once (a UUIDv7), so a save repeated after a lost answer is the same rule; its
// row is stored first and its name after it, as the agent tool writes them (`agent_platform.automation`), and a repeated
// save reads the rule first and never replaces what its first save stored (`createRule`). No stored rule is sent whole:
// `PUT /v1/orgs/{org}/rules/{rule}` takes no version, so such a write could undo another admin's save; switching a rule
// off and on follows with the version of a rule (#2277) in a pull request of its own. Only an admin of the
// organization writes (D-906-2, the hub decides); every member reads. Code of the feature: called only while the hub has
// work management on and only by a reader of the organization's scope.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { ScopeEvents } from '../store/slices/events';
import { changeOrgEvent, newestByRef, readKindToStart, refLocked } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';

/** The sealed kind of a rule's name and description. */
export const RULE_KIND = 'rule.profile';

/** A rule's sealed name: 1-100 characters on one line; its description 1-2000 characters (`body_rule_profile`). */
export const RULE_NAME_MAX = 100;
export const RULE_DESCRIPTION_MAX = 2000;

/** The hub's bounds (`agent_hub.automation.store`): rules not archived per organization - so one page of the live
 *  rules is the whole list -, and the most items of a page. */
export const RULES_LIVE_MAX = 200;
export const PAGE_MAX = 200;

/** The most a figure of the rules list may be (`contracts/api/org-rules.response.json`: each figure 0 to 2001, the
 *  hub's `STORED_MAX` + 1, the agent tool's `FIGURE_MAX`): a page never shows a figure the contract excludes. */
export const RULE_FIGURE_MAX = 2001;

/** The most runs the page of a rule shows, as many as the task page shows (`TASK_RUNS_SHOWN`): with the rule's facts
 *  and its description the page stays within one screen height (calm page C2); the rest is its full list (C3). */
export const RUNS_SHOWN = 5;

/** The hub's total of a rule's runs in one workgroup (`contracts/api/org-rule-runs.response.json`, #2407): counted
 *  exactly up to `RUNS_TOTAL_MAX` (the hub's `RUNS_TOTAL_MAX`), `RUNS_TOTAL_BOUND` - the contract's `maximum` - means
 *  more than that; a page never shows a total the contract excludes. */
export const RUNS_TOTAL_MAX = 10_000;
export const RUNS_TOTAL_BOUND = RUNS_TOTAL_MAX + 1;

export const TRIGGERS = [
  'task_created',
  'status_changed',
  'field_changed',
  'children_done',
  'pull_opened',
  'pull_merged',
  'due_reached',
] as const;
export type TriggerKind = (typeof TRIGGERS)[number];

export const OUTCOMES = [
  'done',
  'unchanged',
  'not_matched',
  'skipped',
  'no_access',
  'failed',
  'depth',
  'loop',
  'throttled',
] as const;
export type Outcome = (typeof OUTCOMES)[number];

export const RULE_STATES = ['enabled', 'disabled', 'archived'] as const;
export type RuleState = (typeof RULE_STATES)[number];

/** The categories a `status` action names (`task_status`). */
export const CATEGORIES = ['todo', 'inProgress', 'completed'] as const;
/** The fields an action `field` sets (`SET_FIELDS` of the catalog). */
export const SET_FIELDS = [
  'urgency',
  'topic_id',
  'resolution_id',
  'sprint_id',
  'points',
  'start_date',
  'due_date',
  'estimate_seconds',
  'remaining_seconds',
] as const;
export type SetField = (typeof SET_FIELDS)[number];
/** Who a `notify` action tells by a word (else a person's ID). */
export const NOTIFY_WORDS = ['assignee', 'reporter', 'watchers', 'actor'] as const;

export interface Trigger {
  readonly kind: TriggerKind;
  /** The task field of `field_changed`. */
  readonly field?: string;
}

/** The condition: the hub part of a query (`where`, a `query_node` kept as the hub sent it) and who caused the change. */
export interface Condition {
  readonly where?: unknown;
  /** `person`, `nobody` or one person's ID. The hub alone evaluates it: a change by the person's agent with full access
   *  is the person's (ADR-4749); the platform, a session's agent and a rule are nobody. */
  readonly actor?: string;
}

export type Action =
  | { readonly kind: 'status'; readonly status: (typeof CATEGORIES)[number] }
  | { readonly kind: 'status'; readonly status_id: string }
  | { readonly kind: 'assign'; readonly to: string }
  | { readonly kind: 'field'; readonly field: SetField; readonly value: string | number | null }
  | { readonly kind: 'watch'; readonly who: string }
  | { readonly kind: 'notify'; readonly to: string }
  | { readonly kind: 'offer' };

/** A rule as `PUT /v1/orgs/{org}/rules/{rule}` takes it (`automation_rule_spec`). */
export interface RuleSpec {
  readonly topic_id: string | null;
  readonly trigger: Trigger;
  readonly condition: Condition;
  readonly actions: readonly Action[];
  readonly enabled: boolean;
}

/** A rule as the hub holds it (`automation_rule`). */
export interface Rule {
  readonly id: string;
  readonly topic: string | null;
  readonly trigger: Trigger;
  readonly condition: Condition;
  readonly actions: readonly Action[];
  readonly state: RuleState;
  readonly version: number;
  readonly savedBy: string;
  readonly savedAt: string;
  readonly createdBy: string;
  readonly createdAt: string;
  readonly archivedAt: string | null;
}

/** One run of a rule on a task (`automation_run`). */
export interface Run {
  readonly id: string;
  readonly rule: string;
  readonly ruleVersion: number;
  readonly task: string;
  readonly trigger: TriggerKind;
  readonly outcome: Outcome;
  readonly depth: number;
  readonly at: string;
}

/** One ready rule of the catalog. */
export interface Template {
  readonly template: string;
  readonly rule: RuleSpec;
}

/** A page of a list and the position of the next one (null: the last page). */
export interface Paged<T> {
  readonly items: readonly T[];
  readonly next: string | null;
}

/** The hub's figures of a list of rules: its scope's rules by state (`GET …/rules`, `figures`), and the number of its
 *  rules that are not archived (`live`, the total of the landing page's list: "Show all {n}"; null from a hub of before
 *  it - the page adds no figures in its place). */
export interface RuleFigures {
  readonly enabled: number;
  readonly disabled: number;
  readonly archived: number;
  readonly live: number | null;
}

/** The bound of the organization that refuses a new rule (`full_reason`): its rules that are not archived (`live`;
 *  archiving one frees a place) or all it stores, the archived ones included (`stored`; archiving frees none). */
export type FullReason = 'live' | 'stored';
export const FULL_REASONS: readonly FullReason[] = ['live', 'stored'];

/** A page of the runs of a rule with the hub's total of them in the workgroup, the same on every page and counted in the
 *  statement of the rows (`total`, up to `RUNS_TOTAL_BOUND`: more than `RUNS_TOTAL_MAX`); null from a hub of before it.
 *  The page names it and never counts the runs it holds (ADR-906 invariant 7). */
export interface RunsPage extends Paged<Run> {
  readonly total: number | null;
}

/** A page of rules with what the hub says of the whole scope: its figures, whether the organization holds as many
 *  rules as it may (`full`) and which bound it reached (`fullReason`); each null from a hub that names none (a hub of
 *  before them, during a rollout), the reason also for one this page does not know. */
export interface RulesPage extends Paged<Rule> {
  readonly figures: RuleFigures | null;
  readonly full: boolean | null;
  readonly fullReason: FullReason | null;
}

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const isId = (value: unknown): value is string => typeof value === 'string' && UUID_RE.test(value);
const isTime = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const isOneOf = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);
const isFieldName = (value: unknown): value is string =>
  typeof value === 'string' && /^[a-z][a-z0-9_]{0,62}$/.test(value);
const keysWithin = (value: Record<string, unknown>, allowed: readonly string[]) =>
  Object.keys(value).every((key) => allowed.includes(key));

const out = (): never => {
  throw new HubError('unavailable', 200);
};

function parseTrigger(value: unknown): Trigger | null {
  if (!isRecord(value) || !keysWithin(value, ['kind', 'field']) || !isOneOf(TRIGGERS, value.kind)) return null;
  if ((value.kind === 'field_changed') !== (value.field !== undefined)) return null;
  if (value.field === undefined) return { kind: value.kind };
  return isFieldName(value.field) ? { kind: value.kind, field: value.field } : null;
}

function parseCondition(value: unknown): Condition | null {
  if (!isRecord(value) || !keysWithin(value, ['where', 'actor'])) return null;
  const actor = value.actor;
  if (actor !== undefined && actor !== 'person' && actor !== 'nobody' && !isId(actor)) return null;
  if (value.where !== undefined && !isRecord(value.where)) return null;
  return {
    ...(value.where !== undefined && { where: value.where }),
    ...(actor !== undefined && { actor: actor as string }),
  };
}

const isPerson = (value: unknown, ...words: string[]): value is string =>
  isId(value) || (typeof value === 'string' && words.includes(value));

function parseAction(value: unknown): Action | null {
  if (!isRecord(value)) return null;
  const only = (...keys: string[]) => keysWithin(value, ['kind', ...keys]) && keys.every((key) => key in value);
  switch (value.kind) {
    case 'status':
      if (only('status') && isOneOf(CATEGORIES, value.status)) return { kind: 'status', status: value.status };
      return only('status_id') && isId(value.status_id) ? { kind: 'status', status_id: value.status_id } : null;
    case 'assign':
      return only('to') && isPerson(value.to, 'actor', 'nobody') ? { kind: 'assign', to: value.to } : null;
    case 'field': {
      if (!only('field', 'value') || !isOneOf(SET_FIELDS, value.field)) return null;
      const given = value.value;
      const fits = given === null || typeof given === 'string' || Number.isSafeInteger(given);
      return fits ? { kind: 'field', field: value.field, value: given as string | number | null } : null;
    }
    case 'watch':
      return only('who') && isPerson(value.who, 'actor') ? { kind: 'watch', who: value.who } : null;
    case 'notify':
      return only('to') && isPerson(value.to, ...NOTIFY_WORDS) ? { kind: 'notify', to: value.to } : null;
    case 'offer':
      return only() ? { kind: 'offer' } : null;
    default:
      return null;
  }
}

function parseActions(value: unknown): Action[] | null {
  if (!Array.isArray(value) || value.length < 1 || value.length > 10) return null;
  const actions = value.map(parseAction);
  return actions.every((action) => action !== null) ? (actions as Action[]) : null;
}

/** A rule of an answer (`automation_rule`); out of form: null. */
export function parseRule(value: unknown): Rule | null {
  if (!isRecord(value) || !isId(value.rule_id) || !isOneOf(RULE_STATES, value.state)) return null;
  if (value.topic_id !== null && !isId(value.topic_id)) return null;
  const trigger = parseTrigger(value.trigger);
  const condition = parseCondition(value.condition);
  const actions = parseActions(value.actions);
  if (trigger === null || condition === null || actions === null) return null;
  if (!Number.isSafeInteger(value.version) || (value.version as number) < 1) return null;
  if (!isId(value.saved_by) || !isTime(value.saved_at) || !isId(value.created_by) || !isTime(value.created_at)) {
    return null;
  }
  if (value.archived_at !== null && !isTime(value.archived_at)) return null;
  return {
    id: value.rule_id,
    topic: value.topic_id as string | null,
    trigger,
    condition,
    actions,
    state: value.state,
    version: value.version as number,
    savedBy: value.saved_by,
    savedAt: value.saved_at,
    createdBy: value.created_by,
    createdAt: value.created_at,
    archivedAt: value.archived_at as string | null,
  };
}

/** A run of an answer (`automation_run`); out of form: null. */
export function parseRun(value: unknown): Run | null {
  if (!isRecord(value) || !isId(value.run_id) || !isId(value.rule_id) || !isId(value.task_id)) return null;
  if (!isOneOf(TRIGGERS, value.trigger) || !isOneOf(OUTCOMES, value.outcome) || !isTime(value.at)) return null;
  if (!Number.isSafeInteger(value.rule_version) || !Number.isSafeInteger(value.depth)) return null;
  return {
    id: value.run_id,
    rule: value.rule_id,
    ruleVersion: value.rule_version as number,
    task: value.task_id,
    trigger: value.trigger,
    outcome: value.outcome,
    depth: value.depth as number,
    at: value.at,
  };
}

/** A page of `key` with the position of the next one (`next_before`, an ID unless `isNext` takes another form), every
 *  item in form; out of form: null. */
export function parsePage<T>(
  body: unknown,
  key: string,
  item: (value: unknown) => T | null,
  isNext: (value: unknown) => value is string = isId,
): Paged<T> | null {
  if (!isRecord(body) || !Array.isArray(body[key]) || (body[key] as unknown[]).length > PAGE_MAX) return null;
  if (body.next_before !== null && !isNext(body.next_before)) return null;
  const items = (body[key] as unknown[]).map(item);
  return items.every((found) => found !== null) ? { items: items as T[], next: body.next_before } : null;
}

/** A figure of the rules list: a whole number from 0 to `RULE_FIGURE_MAX`. */
const isCount = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= RULE_FIGURE_MAX;

/** The answer of `GET …/rules` with its figures, `full` and `full_reason`, each null where the hub names none; out of
 *  form: null. */
export function parseRules(body: unknown): RulesPage | null {
  const page = parsePage(body, 'rules', parseRule);
  if (page === null || !isRecord(body)) return null;
  const { figures, full, full_reason: reason } = body;
  if (full !== undefined && typeof full !== 'boolean') return null;
  if (reason !== undefined && reason !== null && typeof reason !== 'string') return null;
  // a reason this page does not know (a later hub's) is full without a reason: the page says no reason it cannot read
  const told = { full: full ?? null, fullReason: isOneOf(FULL_REASONS, reason) ? reason : null };
  if (figures === undefined) return { ...page, figures: null, ...told };
  if (!isRecord(figures) || !isCount(figures.enabled) || !isCount(figures.disabled) || !isCount(figures.archived)) {
    return null;
  }
  if (figures.live !== undefined && !isCount(figures.live)) return null;
  return {
    ...page,
    figures: {
      enabled: figures.enabled,
      disabled: figures.disabled,
      archived: figures.archived,
      live: figures.live ?? null,
    },
    ...told,
  };
}
/** A total of runs: a whole number from 0 to `RUNS_TOTAL_BOUND`. */
const isRunsTotal = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= RUNS_TOTAL_BOUND;

/** The answer of `GET …/rules/{rule}/runs` with the hub's total of the runs (null from a hub of before it, #2407); a
 *  total out of the contract's range is an answer out of form: null. */
export function parseRuns(body: unknown): RunsPage | null {
  const page = parsePage(body, 'runs', parseRun);
  if (page === null || !isRecord(body)) return null;
  if (body.total === undefined) return { ...page, total: null };
  return isRunsTotal(body.total) ? { ...page, total: body.total } : null;
}

/** The ready rules of the catalog's answer (`GET …/rule-catalog`); out of form: null. */
export function parseTemplates(body: unknown): Template[] | null {
  const catalog = isRecord(body) ? body.catalog : undefined;
  if (!isRecord(catalog) || !Array.isArray(catalog.templates) || catalog.templates.length > 20) return null;
  const templates: Template[] = [];
  for (const item of catalog.templates) {
    if (!isRecord(item) || typeof item.template !== 'string' || !/^[a-z][a-z0-9_]{0,63}$/.test(item.template)) {
      return null;
    }
    const rule = item.rule;
    if (!isRecord(rule) || typeof rule.enabled !== 'boolean' || (rule.topic_id !== null && !isId(rule.topic_id))) {
      return null;
    }
    const trigger = parseTrigger(rule.trigger);
    const condition = parseCondition(rule.condition);
    const actions = parseActions(rule.actions);
    if (trigger === null || condition === null || actions === null) return null;
    templates.push({
      template: item.template,
      rule: { topic_id: rule.topic_id as string | null, trigger, condition, actions, enabled: rule.enabled },
    });
  }
  return templates;
}

// every path is a literal of its route, so the parity check of the routes the web client calls reads it
// (`tests/platform/test_agent_parity.py`)
const seg = encodeURIComponent;

/** Which rules a list reads: of one topic and of the whole organization (`topic`), the archived ones only. */
export interface RulesQuery {
  readonly topic?: string | undefined;
  readonly archived?: boolean;
  readonly before?: string | undefined;
  /** The rules of the page (`PAGE_MAX` when absent): a landing page reads no more than it shows. */
  readonly limit?: number;
}

/** One page of the rules of `org` (newest ID first, at most `PAGE_MAX`). */
export async function readRulesPage(
  context: Pick<TasksContext, 'client'>,
  org: string,
  query: RulesQuery = {},
): Promise<RulesPage> {
  const params = new URLSearchParams({ limit: String(query.limit ?? PAGE_MAX) });
  if (query.topic !== undefined) params.set('topic', query.topic);
  if (query.archived === true) params.set('archived', 'true');
  if (query.before !== undefined) params.set('before', query.before);
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/rules?${params.toString()}`);
  return parseRules(body) ?? out();
}

/** One rule of `org`; `404` when the organization holds none of that ID. */
export async function readRule(context: Pick<TasksContext, 'client'>, org: string, rule: string): Promise<Rule> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/rules/${seg(rule)}`);
  const found = isRecord(body) ? parseRule(body.rule) : null;
  return found !== null && found.id === rule ? found : out();
}

/** The ready rules of the catalog of `org`. */
export async function readTemplates(context: Pick<TasksContext, 'client'>, org: string): Promise<Template[]> {
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/rule-catalog`);
  return parseTemplates(body) ?? out();
}

/** One page of the runs of `rule` on the tasks of the workgroup `wg` (newest first). */
export async function readRuns(
  context: Pick<TasksContext, 'client'>,
  org: string,
  rule: string,
  wg: string,
  limit: number,
  before?: string,
): Promise<RunsPage> {
  const params = new URLSearchParams({ workgroup: wg, limit: String(limit) });
  if (before !== undefined) params.set('before', before);
  const body = await context.client.request('GET', `/v1/orgs/${seg(org)}/rules/${seg(rule)}/runs?${params.toString()}`);
  const page = parseRuns(body) ?? out();
  return page.items.every((run) => run.rule === rule) ? page : out();
}

/** The answer of `createRule`: `stored` - the rule `id` holds exactly the submitted rule; `changed` - a rule of that ID is
 *  stored and differs from it or is archived (another admin changed it since the first save stored it), so the caller
 *  writes nothing more for it. */
export interface Creation {
  readonly outcome: 'stored' | 'changed';
  readonly rule: Rule;
}

/** A value as text with the keys of every object sorted, so two values compare by content alone. */
const canonical = (value: unknown): string =>
  JSON.stringify(value, (_key, item: unknown) =>
    item !== null && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => (a < b ? -1 : 1)))
      : item,
  );

/** Whether the stored `rule` is exactly `spec`: its scope, trigger, condition and actions, and switched as submitted
 *  (an archived rule never is). */
export function holdsSpec(rule: Rule, spec: RuleSpec): boolean {
  return (
    rule.state === (spec.enabled ? 'enabled' : 'disabled') &&
    rule.topic === spec.topic_id &&
    canonical(rule.trigger) === canonical(spec.trigger) &&
    canonical(rule.condition) === canonical(spec.condition) &&
    canonical(rule.actions) === canonical(spec.actions)
  );
}

/**
 * Reads the rule `id` an earlier save of this client stored and answers whether it still is exactly `spec`
 * (`holdsSpec`): `changed` when another admin changed or archived it since. Read before anything more is written for it
 * (its name after a name that failed); it never stores the rule, so a rule the hub does not find is a failure.
 */
export async function recheckRule(
  context: Pick<TasksContext, 'client'>,
  org: string,
  id: string,
  spec: RuleSpec,
): Promise<Creation> {
  const found = await readRule(context, org, id);
  return { outcome: holdsSpec(found, spec) ? 'stored' : 'changed', rule: found };
}

/** A further request of a save not sent, because the reader lost the access it needs since the save began (invariant
 *  16): a request already on its way cannot be recalled, but none follows it. */
export class AccessLost extends Error {
  constructor() {
    super('access_lost');
    this.name = 'AccessLost';
  }
}

/** `client`, asking `allowed` right as each request is handed to it and refusing it once the access is gone
 *  (`AccessLost`): nothing awaited lies between the check and the send, also not the sealing of an event. */
function guardedClient(client: TasksContext['client'], allowed: () => boolean): TasksContext['client'] {
  return {
    // the check runs as the request is handed over, before anything is awaited
    request: async (method, target, options) => {
      if (!allowed()) throw new AccessLost();
      return client.request(method, target, options);
    },
  };
}

/**
 * Creates the rule `id` under the ID the client chose once (module comment) and answers the stored rule. The rule is read
 * first: a save repeated after a lost answer finds the rule its first save stored and leaves it as it is, so a `PUT` is
 * sent only for an ID the organization holds no rule of (`404`). Nobody else knows that ID before the hub stored it, so
 * the `PUT` replaces nothing. The rule found is `stored` only when it is exactly `spec` (`recheckRule`); one another
 * admin changed or archived since is `changed`. A stored rule is never sent whole: the switch follows with the version
 * of a rule (#2277). `allowed` is asked as each request is sent (`guardedClient`): once false, nothing more is read or
 * stored (`AccessLost`).
 */
export async function createRule(
  context: Pick<TasksContext, 'client'>,
  org: string,
  id: string,
  spec: RuleSpec,
  allowed: () => boolean = () => true,
): Promise<Creation> {
  const client = guardedClient(context.client, allowed);
  try {
    return await recheckRule({ client }, org, id, spec);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
  const body = await client.request('PUT', `/v1/orgs/${seg(org)}/rules/${seg(id)}`, { body: spec });
  const rule = isRecord(body) ? parseRule(body.rule) : null;
  return rule !== null && rule.id === id ? { outcome: 'stored', rule } : out();
}

/** Archives the rule `id`: it runs no more; a repetition changes nothing. */
export async function archiveRule(context: Pick<TasksContext, 'client'>, org: string, id: string): Promise<Rule> {
  const body = await context.client.request('POST', `/v1/orgs/${seg(org)}/rules/${seg(id)}/archive`, { body: {} });
  const rule = isRecord(body) ? parseRule(body.rule) : null;
  return rule !== null && rule.id === id && rule.state === 'archived' ? rule : out();
}

/** The name and description of a rule as the reader sees them: sealed, `locked` when the newest event cannot be opened
 *  here, `none` without a name event (a rule saved without one, or whose name could not be stored). */
export type RuleProfile =
  | { readonly kind: 'named'; readonly name: string; readonly description: string | null }
  | { readonly kind: 'locked' }
  | { readonly kind: 'none' };

/** The length of a text in code points, as the contract's JSON schema counts it (never UTF-16 units). */
const codePoints = (text: string): number => [...text].length;
const isRuleName = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && codePoints(value) <= RULE_NAME_MAX && !/[\r\n]/.test(value);
const isDescription = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && codePoints(value) <= RULE_DESCRIPTION_MAX;

/** The profile of the rule `ref` in the organization's events. */
export function ruleProfile(scope: ScopeEvents | undefined, ref: string): RuleProfile {
  if (scope === undefined) return { kind: 'none' };
  if (refLocked(scope, RULE_KIND, ref)) return { kind: 'locked' };
  const body = newestByRef(scope, RULE_KIND).get(ref)?.body;
  // a body out of its contract is no profile (a member wrote it; the hub cannot check a sealed body)
  if (!isRecord(body) || !isRuleName(body.name) || !keysWithin(body, ['name', 'description'])) return { kind: 'none' };
  if (body.description !== undefined && !isDescription(body.description)) return { kind: 'none' };
  return { kind: 'named', name: body.name, description: (body.description as string | undefined) ?? null };
}

/** The profiles of `refs`, by ref. */
export function ruleProfiles(
  scope: ScopeEvents | undefined,
  refs: readonly string[],
): ReadonlyMap<string, RuleProfile> {
  return new Map(refs.map((ref) => [ref, ruleProfile(scope, ref)]));
}

/** A name as the person typed it, trimmed; null when it breaks the contract (1-100 characters, one line). */
export function checkedRuleName(text: string): string | null {
  const name = text.trim();
  return isRuleName(name) ? name : null;
}

/** A description as typed, trimmed: `''` for none; null when it is longer than the contract takes. */
export function checkedDescription(text: string): string | null {
  const description = text.trim();
  return codePoints(description) <= RULE_DESCRIPTION_MAX ? description : null;
}

/** Reads every rule profile of `org` to the start (a list's names are never decided on a bounded pull). */
export function readRuleNames(context: TasksContext, org: string): Promise<number> {
  return readKindToStart(context, org, RULE_KIND);
}

/** Seals the name and description of the rule `ref` (`changeOrgEvent`: the newest event read first, refused while it is
 *  locked); an empty description is left out. `allowed` is asked as each request is sent - the read and the event, after
 *  its sealing (`guardedClient`): once false, nothing more is sent (`AccessLost`). */
export async function writeRuleProfile(
  context: TasksContext,
  org: string,
  ref: string,
  name: string,
  description: string,
  allowed: () => boolean = () => true,
): Promise<void> {
  // the shared writer as it is, with a client that refuses each request once the access is gone
  const guarded: TasksContext = { ...context, client: guardedClient(context.client, allowed) };
  try {
    await changeOrgEvent(guarded, org, RULE_KIND, ref, () => ({ name, ...(description !== '' && { description }) }));
  } catch (error) {
    // the writer's own checks (membership) refuse before any request once the scope is gone: that is the lost access
    if (!allowed()) throw new AccessLost();
    throw error;
  }
}

/** One row per rule of reads made one after another (the live rules and the archived ones, side by side): a rule
 *  archived between two reads is in both, and its archived row wins - an archive is never undone. The first position of
 *  each rule is kept. */
export function oneRowPerRule(rules: readonly Rule[]): Rule[] {
  const rows = new Map<string, Rule>();
  for (const rule of rules) {
    const known = rows.get(rule.id);
    if (known === undefined || (known.state !== 'archived' && rule.state === 'archived')) rows.set(rule.id, rule);
  }
  return [...rows.values()];
}

/** The code of a full list whose reads still differ after their one re-read (`useRulesRead`): a rule changed its state
 *  between both pairs of reads, so no pair is the complete list. */
export const RULES_INCONSISTENT = 'rules_inconsistent';

/** Whether the hub's figures of two answers of one scope differ: a rule changed its state between them (null: a hub that
 *  names none, nothing to compare). */
export function figuresDiffer(a: RuleFigures | null, b: RuleFigures | null): boolean {
  if (a === null || b === null) return false;
  return a.enabled !== b.enabled || a.disabled !== b.disabled || a.archived !== b.archived || a.live !== b.live;
}

/** The rules in the order the pages show them: those of the whole organization and of a topic as the hub sends them
 *  (newest ID first), enabled before disabled, archived last. */
export function shownOrder(rules: readonly Rule[]): Rule[] {
  const rank = { enabled: 0, disabled: 1, archived: 2 } as const;
  return [...rules].sort((a, b) => rank[a.state] - rank[b.state]);
}
