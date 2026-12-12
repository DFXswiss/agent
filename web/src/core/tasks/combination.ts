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
// - `combinationBody`: the four fields of `POST /v1/tasks` for a chosen combination.
// - `combinationKey` / `sameTriple`: one text per triple for a select, and the comparison of two triples.
// - `familyModels`: the models of the organization's list that belong to a family, as the hub names it per model
//   (`provider_family`); the model of a task changes only inside its family.
// - `failureDetail`, `sendErrorDetail`, `sessionDetail`: the missing part of `combination_unavailable`
//   (`device_runtime`, `credential`, `relay`, `feature_off`) from a refused send (the error's `detail.reason`) or a
//   session row that waits or failed with that reason (`combination_detail`).
// - `awaitingOwner`: the subscription rows of the relayed families, listed but not offered until the owner decides.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import type { StoreState } from '../store';
import type { TaskRow } from '../store/slices/tasks';
import { featureOn } from '../work/features';
import type { OrgModels } from './models';

export const MULTI_AGENT = 'multi_agent';

/** The program a task of a hub without ADR-1027 runs (and the only one with a terminal of its own). */
export const CLAUDE_CODE = 'claude-code';

/** The failure reason of a session whose combination cannot run (ADR-1027 section 6). */
export const COMBINATION_UNAVAILABLE = 'combination_unavailable';

/** The details of `combination_unavailable` the catalog names; any other detail is shown with the generic text. */
export const FAILURE_DETAILS = ['device_runtime', 'credential', 'relay', 'feature_off'] as const;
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

/** What `GET /v1/workgroups/{wg}` says about agents: the default (null from a hub without one) and the allowed rows. */
export interface AgentSetup {
  readonly default: Combination | null;
  readonly combinations: readonly AgentTriple[];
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

/** The parts of `GET /v1/workgroups/{wg}` about agents (malformed rows dropped, duplicates kept once). */
export function parseAgentSetup(body: unknown): AgentSetup {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const rows = Array.isArray(body.agent_combinations) ? body.agent_combinations.map(tripleOf) : [];
  const seen = new Set<string>();
  const combinations = rows.filter((row): row is AgentTriple => {
    if (row === null || seen.has(combinationKey(row))) return false;
    seen.add(combinationKey(row));
    return true;
  });
  return { default: combinationOf(body.agent_default), combinations };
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

/** The task runs another program than Claude Code (only with a pinned combination that says so). */
export function otherProgram(row: TaskRow): boolean {
  const pinned = taskCombination(row);
  return pinned !== null && pinned.agent_program !== CLAUDE_CODE;
}

/** The provider families of the model list of a hub that names no family per model (before ADR-1027). */
export const LEGACY_FAMILIES: readonly string[] = ['claude', 'openrouter'];

/**
 * The models of `list` that belong to `family`, as the hub names them (`provider_family` of each model). A list in which
 * no model names a family comes from a hub before ADR-1027: it serves the families of that time only, so it is offered
 * unchanged for those and not at all for another family (the task then takes the family's default model).
 */
export function familyModels(list: OrgModels, family: string): OrgModels {
  const named = list.models.some((item) => item.family !== undefined);
  if (!named) return LEGACY_FAMILIES.includes(family) ? list : { ...list, models: [], withheld: [] };
  return { ...list, models: list.models.filter((item) => item.family === family), withheld: [] };
}

/** The `detail` of a `combination_unavailable` failure: a known detail, else null (the generic text). */
export function failureDetail(value: unknown): FailureDetail | null {
  return (FAILURE_DETAILS as readonly unknown[]).includes(value) ? (value as FailureDetail) : null;
}

/** The detail of a refused send `combination_unavailable`: the error body's `detail.reason` (`common.json#/$defs/error`,
 *  03-api.md section 4.6.7), else null. */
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

/**
 * The combinations the hub lists that wait for an open decision of the owner (ADR-1027: a subscription login of a family
 * served through the relay would bring its token into the VM). The hub refuses them; the pickers list them disabled with
 * the note "awaiting owner decision" until the decision falls and this list is emptied.
 */
export const AWAITING_OWNER: readonly AgentTriple[] = [
  { agent_program: 'codex-app-server', provider_family: 'openai', access_kind: 'subscription' },
  { agent_program: 'antigravity-cli', provider_family: 'google', access_kind: 'subscription' },
];

/** The triple waits for the owner's decision (`AWAITING_OWNER`). */
export const awaitingOwner = (triple: AgentTriple): boolean => AWAITING_OWNER.some((row) => sameTriple(row, triple));
