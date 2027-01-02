// The agent combination of a task (ADR-1027): agent program, provider family and access kind, plus the model inside
// the family. A task is pinned to one combination at its creation and keeps it for its whole life; the hub holds the
// table of the allowed combinations (`agent_combinations` of `GET /v1/workgroups/{wg}`) and the workgroup's default
// (`agent_default`). The client holds no table of its own and decides nothing (KONZEPT E-58, CONTRIBUTING.md "The
// frontend shows what the database holds"): it offers what the hub lists, sends what the person chose and shows the
// hub's answer - also the refusal of a program no device can run now.
//
// - `multiAgentOn`: the hub's feature switch `multi_agent` (`GET /v1/config`, `core/work/features.ts`). Off: no field,
//   no request field, no display - the client behaves exactly as before ADR-1027.
// - `loadAgentSetup`: `GET /v1/workgroups/{wg}` - the default and the allowed combinations (each read anew; no cache).
// - `setAgentDefault`: `PUT /v1/workgroups/{wg}/agent-default` (workgroup admins; `403` for anybody else).
// - `taskCombination`: the pinned `combination` of a task answer; null from a hub that sends none.
// - `programOf`: the agent program of a task as the hub names it for every task (`agent_program` of the task row); the
//   client never takes a task without a combination for one of a program of its own choice.
// - `combinationBody`: the four fields of `POST /v1/tasks` for a chosen combination.
// - `combinationKey` / `sameTriple`: one text per triple for a select, and the comparison of two triples.
// - `familyModels`: the models of the organization's list that belong to a family, as the hub names it per model
//   (`provider_family`, also the relayed families' models from the hub's table); the model of a task changes only
//   inside its family, and with a known access kind only among the models that kind runs (a task on DFX access is
//   offered the models of DFX access - the DeepSeek models of the family `openrouter` -, a task on a Claude access
//   the Claude models).
// - `failureDetail`, `sendErrorDetail`, `sessionDetail`: the missing part of `combination_unavailable`
//   (`device_runtime`, `credential`, `relay`, `feature_off`; `subagents`, `profile`, `restore` for a session the further
//   programs do not run yet, ADR-1027 section 13) from a refused send (the error's `detail.reason`) or a session row
//   that waits or failed with that reason (`combination_detail`); a refused send may also name `owner_decision_open`.
// - `missesAccess`: a task that found no model access and continues once its owner logs in, of either program.
// - `offered` / `heldFor`: whether the hub lets a row be chosen now (its `held`, e.g. `owner_decision_open` for the
//   subscription logins awaiting the owner's decision) - the client keeps no list of such rows.
// - The migrated default (`currentAccess`): the creator's current access, from which the hub chooses program, family
//   and kind at each task's creation; a composer left on it sends no combination. `automatic`: the hub says that it
//   chooses the program of a task without a combination (`agent_program_choice`), whatever default is stored, so a
//   model of either program may go with such a task. A hub that does not say so refuses a model of the second one.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { StoreState } from '../store';
import type { TaskRow } from '../store/slices/tasks';
import { SUBSCRIPTIONS } from '../subscriptions/kinds';
import { featureOn } from '../work/features';
import type { OrgModels } from './models';

export const MULTI_AGENT = 'multi_agent';

/** Whether the agent program runs every session type (the hub's `combinations.FULL_PROGRAMS`, ADR-1027 section 13): an
 *  orchestrator session runs only such a program, and the hub refuses another one. These are the programs of the
 *  registry, each the same. */
export const fullProgram = (program: string): boolean => SUBSCRIPTIONS.some((entry) => entry.program === program);

/** The failure reason of a session whose combination cannot run (ADR-1027 section 6). */
export const COMBINATION_UNAVAILABLE = 'combination_unavailable';

/** The failure reason of a session without a pinned combination that found no model access (ADR-079). */
export const MODEL_ACCESS_UNAVAILABLE = 'model_access_unavailable';

/** The details of `combination_unavailable` the catalog names (the session's `combination_detail`, and the refusal's
 *  `detail.reason`, which may also be `owner_decision_open`); any other is shown with the generic text. */
export const FAILURE_DETAILS = [
  'device_runtime',
  'credential',
  'relay',
  'feature_off',
  'subagents',
  'profile',
  'restore',
  'owner_decision_open',
] as const;
export type FailureDetail = (typeof FAILURE_DETAILS)[number];

/** Agent program, provider family and access kind: what a task keeps for its whole life. */
export interface AgentTriple {
  readonly agent_program: string;
  readonly provider_family: string;
  readonly access_kind: string;
}

/** A triple with the model inside its family (null: the family's default). */
export interface Combination extends AgentTriple {
  readonly model_id: string | null;
}

/** One row of `agent_combinations` (`api/objects.json#/$defs/agent_combination_row`): the triple and `held` - why the
 *  hub does not let it be chosen now (`owner_decision_open`), null when it can be chosen. `early_compaction` is kept
 *  only as false: the hub says that the program has no setting to compact a conversation earlier (ADR-5798). */
export interface AgentRow extends AgentTriple {
  readonly held: string | null;
  readonly early_compaction?: false;
}

/** What `GET /v1/workgroups/{wg}` says about agents: the default (a full combination, null from a hub without one or
 *  for the migrated default), whether the default is the migrated one - the creator's current access,
 *  from which the hub chooses the program at each task's creation (`currentAccess`) -, whether the hub chooses among
 *  both programs (`automatic`: its `agent_program_choice`; false from an older hub) - and the rows. */
export interface AgentSetup {
  readonly default: Combination | null;
  readonly currentAccess: boolean;
  readonly automatic: boolean;
  readonly combinations: readonly AgentRow[];
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';

/** Whether the hub has the feature `multi_agent` switched on. */
export const multiAgentOn = (state: StoreState): boolean => featureOn(state.config.config, MULTI_AGENT);

/** A well-formed triple, else null. */
export function tripleOf(value: unknown): AgentTriple | null {
  if (!isRecord(value)) return null;
  const { agent_program: program, provider_family: family, access_kind: kind } = value;
  if (!isText(program) || !isText(family) || !isText(kind)) return null;
  return { agent_program: program, provider_family: family, access_kind: kind };
}

/** A well-formed combination (a triple with `model_id` text or null/absent), else null. */
export function combinationOf(value: unknown): Combination | null {
  const triple = tripleOf(value);
  if (triple === null) return null;
  const model = (value as Record<string, unknown>).model_id ?? null;
  if (model !== null && !isText(model)) return null;
  return { ...triple, model_id: model };
}

/** One text per triple (the value of an option of a select). */
export const combinationKey = (triple: AgentTriple): string =>
  `${triple.agent_program}/${triple.provider_family}/${triple.access_kind}`;

/** Both name the same program, family and access kind. */
export const sameTriple = (a: AgentTriple | null, b: AgentTriple | null): boolean =>
  a !== null && b !== null && combinationKey(a) === combinationKey(b);

/** A well-formed row of `agent_combinations` (`held` text, or null/absent: can be chosen), else null. */
export function rowOf(value: unknown): AgentRow | null {
  const triple = tripleOf(value);
  if (triple === null) return null;
  const held = (value as Record<string, unknown>).held ?? null;
  if (held !== null && !isText(held)) return null;
  const settable = (value as Record<string, unknown>).early_compaction !== false;
  return { ...triple, held, ...(!settable && { early_compaction: false as const }) };
}

/** The row may be chosen now: the hub holds it back for no reason (`held` null). */
export const offered = (row: AgentRow): boolean => row.held === null;

/** The migrated default of the contract: `agent_program` `auto` (`claude-code` from an older hub) with
 *  `provider_family` and `access_kind` null. */
const migrated = (value: unknown): boolean =>
  isRecord(value) && isText(value.agent_program) && value.provider_family === null && value.access_kind === null;

/** The parts of `GET /v1/workgroups/{wg}` about agents (malformed rows dropped, duplicates kept once). */
export function parseAgentSetup(body: unknown): AgentSetup {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const rows = Array.isArray(body.agent_combinations) ? body.agent_combinations.map(rowOf) : [];
  const seen = new Set<string>();
  const combinations = rows.filter((row): row is AgentRow => {
    if (row === null || seen.has(combinationKey(row))) return false;
    seen.add(combinationKey(row));
    return true;
  });
  return {
    default: combinationOf(body.agent_default),
    currentAccess: migrated(body.agent_default),
    automatic: body.agent_program_choice === true,
    combinations,
  };
}

/**
 * Why the hub holds back the access kind `kind` of `family` (`held` of its rows, e.g. `owner_decision_open`), null when
 * it lists such a row that can be chosen or lists none.
 */
export function heldFor(setup: AgentSetup, family: string, kind: string): string | null {
  const rows = setup.combinations.filter((row) => row.provider_family === family && row.access_kind === kind);
  return rows.length > 0 && rows.every((row) => !offered(row)) ? rows[0]!.held : null;
}

const workgroupPath = (wg: string) => `/v1/workgroups/${encodeURIComponent(wg)}`;

/** `GET /v1/workgroups/{wg}`: the default and the allowed combinations. */
export async function loadAgentSetup(context: Pick<RequestsContext, 'client'>, wg: string): Promise<AgentSetup> {
  return parseAgentSetup(await context.client.request('GET', workgroupPath(wg)));
}

/** `PUT /v1/workgroups/{wg}/agent-default`; returns the default the hub stored (its answer, never the request). */
export async function setAgentDefault(
  context: Pick<RequestsContext, 'client'>,
  wg: string,
  combination: Combination,
): Promise<Combination> {
  const answer = await context.client.request('PUT', `${workgroupPath(wg)}/agent-default`, {
    body: combinationBody(combination),
  });
  const stored = combinationOf(isRecord(answer) && isRecord(answer.agent_default) ? answer.agent_default : answer);
  if (stored === null) throw new HubError('unavailable', 200);
  return stored;
}

/** The four fields of a combination as `POST /v1/tasks` and `PUT …/agent-default` take them. */
export function combinationBody(combination: Combination): Combination {
  return {
    agent_program: combination.agent_program,
    provider_family: combination.provider_family,
    access_kind: combination.access_kind,
    model_id: combination.model_id,
  };
}

/** The pinned combination of a task row (null from a hub without ADR-1027 or a malformed value). */
export const taskCombination = (row: TaskRow): Combination | null => combinationOf(row.combination);

/** The agent program a task runs, as the hub names it for every task (`agent_program` of the task row,
 *  contracts/changes/TASK-AGENT-PROGRAM.md). A row of an older hub names none: then the pinned one, and without a pin
 *  null - the client assumes no program (ADR-3383). */
export const programOf = (row: TaskRow): string | null =>
  isText(row.agent_program) ? row.agent_program : (taskCombination(row)?.agent_program ?? null);

/** Whether the task's page has the tab that shows its text protocol as the agent's terminal does (`?tab=terminal`):
 *  for every program that runs in a terminal, so not for the third (ADR-544); its sessions are followed in the chat.
 *  A task whose program no hub named has the tab, as a task of every registered program has. */
export function terminalTab(row: TaskRow): boolean {
  const program = programOf(row);
  return program === null || fullProgram(program);
}

/** The pinned accesses a login of the task's owner gives, of either agent program (`agent_hub.sessions.model_kinds`). */
const LOGIN_FAMILIES: readonly string[] = ['claude', 'openai'];
const LOGIN_KINDS: readonly string[] = ['subscription', 'api_key'];

/** The task's failed main session found no model access, and the task continues once its owner stores one: without a
 *  pinned combination `model_access_unavailable`, with one `combination_unavailable` with the detail `credential`. */
export function missesAccess(task: TaskRow, main: Parameters<typeof sessionDetail>[0]): boolean {
  if (main.state_reason === MODEL_ACCESS_UNAVAILABLE) return true;
  const pinned = taskCombination(task);
  if (sessionDetail(main) === 'credential' && typeof task.serving_org_id === 'string') return true;
  return (
    sessionDetail(main) === 'credential' &&
    pinned !== null &&
    LOGIN_FAMILIES.includes(pinned.provider_family) &&
    LOGIN_KINDS.includes(pinned.access_kind)
  );
}

/** What continues a task without model access: a login of the kind, for `platform` (DFX access) no login at all, for
 *  `organization` only a login of a subscription of the organization that serves the task. */
export type AskedAccess = 'subscription' | 'api_key' | 'platform' | 'organization';

/** The access to ask for: the subscriptions of the organization the hub names (`serving_org_id`), else the kind of the
 *  task's pin, without a pin what `settings` prefer (those of its owner; `null` for a viewer who does not own the task,
 *  as the hub tells nobody else the owner's preference). */
export function askedAccess(task: TaskRow, settings: unknown): AskedAccess {
  if (typeof task.serving_org_id === 'string') return 'organization';
  const pinned = taskCombination(task);
  const kind = pinned === null ? isRecord(settings) && settings.model_access : pinned.access_kind;
  return kind === 'api_key' || kind === 'platform' ? kind : 'subscription';
}

/** The text of the link that leads to the asked access, the same in the chat's card and on the start page. */
export const CONNECT_KEY: Readonly<Record<AskedAccess, string>> = {
  subscription: 'task.chat.model-access.connect',
  api_key: 'task.chat.model-access.connect.key',
  platform: 'task.chat.model-access.connect.platform',
  organization: 'task.chat.model-access.connect.organization',
};

/** The page that link opens: the owner's model access, for an organization's subscriptions the list that shows them. */
export const accessPage = (asked: AskedAccess): string =>
  asked === 'organization' ? '/subscriptions' : '/subscriptions/access';

/** The provider families of the model list of a hub that names no family per model (before ADR-1027). */
export const LEGACY_FAMILIES: readonly string[] = ['claude', 'openrouter'];

/** A family of the first program: the models a task without a known family may take (`familyModels` of it offers
 *  the catalog's models, never those of a relayed family, which the hub refuses for such a task). */
export const FIRST_FAMILY = 'claude';

/** The family of the second program, whose models the hub also takes for a task whose program it chooses
 *  (`AgentSetup.automatic`): the model then decides the program. */
export const SECOND_FAMILY = 'openai';

/** The access kind of DFX access, the one access kind of the family `openrouter`. */
export const PLATFORM_KIND = 'platform';

/** The family of the models that run on DFX access only. */
export const DFX_FAMILY = 'openrouter';

/** The hub lists an access `platform` for the model that the catalog offers (any reason but `not_offered`). */
const runsOnPlatform = (item: OrgModels['models'][number]): boolean =>
  item.access.some((entry) => entry.kind === PLATFORM_KIND && entry.reason !== 'not_offered');

/**
 * The models of `list` that belong to `family`, as the hub names them (`provider_family` of each model, sent while the
 * feature `multi_agent` is on). The two families of the first program share the hub's catalog - a model the hub names
 * `claude` may also run on DFX access, which its `access` and `state` say -, so either of them is offered the catalog's
 * models as before ADR-1027 (with its withheld ones); a relayed family only its own models. A list in which no model
 * names a family comes from a hub before ADR-1027 or with the feature off: it serves the families of that time only, so
 * it is offered unchanged for those and not at all for another family (the task then takes the family's default model).
 *
 * `kind`: the access kind of a known combination - the agent chosen in the composer, the workgroup default being set,
 * the pin of a task. The hub then takes only a model that access kind runs (its `combinations.model_allowed`), so the
 * list offers exactly those and never one the hub would refuse: for DFX access (`platform`) the catalog's models the
 * hub lists an access `platform` for, which are the models of the family `openrouter` and any model of `claude` the
 * catalog also allows there; for a Claude access the models the hub names `claude`, never one of DFX access only.
 * Without it (a task without a pin, a composer without a chosen agent) both families are offered as before.
 */
export function familyModels(list: OrgModels, family: string, kind?: string): OrgModels {
  const named = list.models.some((item) => item.family !== undefined);
  const first = LEGACY_FAMILIES.includes(family);
  if (!named) return first ? list : { ...list, models: [], withheld: [] };
  if (!first) return { ...list, models: list.models.filter((item) => item.family === family), withheld: [] };
  const catalog = list.models.filter((item) => LEGACY_FAMILIES.includes(item.family ?? ''));
  if (kind === undefined) return { ...list, models: catalog };
  // the withheld models are those of the Claude provider: they belong to no list of DFX access
  if (kind === PLATFORM_KIND) return { ...list, models: catalog.filter(runsOnPlatform), withheld: [] };
  return { ...list, models: catalog.filter((item) => item.family !== DFX_FAMILY) };
}

/**
 * The models of the first program for a task without a pin. The hub's result for a model of DFX access only says what
 * a new task gets, which that model pins to DFX access; a task without a pin is never pinned later and walks its
 * owner's settings instead. The hub names the result for such a task itself (`unpinned` of the model, KONZEPT E-58),
 * and here it takes the place of the model's own: a model the settings bar is listed with the hub's reason and cannot
 * be chosen.
 */
export function unpinnedModels(list: OrgModels): OrgModels {
  const offered = familyModels(list, FIRST_FAMILY);
  const models = offered.models.map((item) =>
    item.unpinned === undefined ? item : { ...item, ...item.unpinned, available: item.unpinned.state === 'available' },
  );
  return { ...offered, models };
}

/** The models of `list` for a task whose program the hub chooses: those of both programs, in the hub's order. */
export function automaticModels(list: OrgModels): OrgModels {
  const first = familyModels(list, FIRST_FAMILY);
  const second = familyModels(list, SECOND_FAMILY);
  const kept = new Set([...first.models, ...second.models]);
  return { ...first, models: list.models.filter((item) => kept.has(item)) };
}

/** The `detail` of a `combination_unavailable` failure: a known detail, else null (the generic text). */
export function failureDetail(value: unknown): FailureDetail | null {
  return (FAILURE_DETAILS as readonly unknown[]).includes(value) ? (value as FailureDetail) : null;
}

/** The detail of a refused send `combination_unavailable`: the error body's `detail.reason` (`common.json#/$defs/error`,
 *  03-api.md section 4.6.8), else null. */
export function sendErrorDetail(failure: unknown): FailureDetail | null {
  if (!(failure instanceof HubError) || failure.code !== COMBINATION_UNAVAILABLE) return null;
  return isRecord(failure.detail) ? failureDetail(failure.detail.reason) : null;
}

/** The session waits or failed because its combination cannot run (`state_reason` `combination_unavailable`). */
export const sessionUnavailable = (row: { readonly state_reason: string | null }): boolean =>
  row.state_reason === COMBINATION_UNAVAILABLE;

/** The missing part of such a session: its row's `combination_detail` (`api/objects.json#/$defs/session_row`), else
 *  null. */
export function sessionDetail(row: {
  readonly state_reason: string | null;
  readonly combination_detail?: unknown;
}): FailureDetail | null {
  return sessionUnavailable(row) ? failureDetail(row.combination_detail) : null;
}
