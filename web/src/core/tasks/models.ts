// The model of a task (ADR-641, 06-web.md sections 4.1 and 5.2b): the one list of the models a person may choose for a
// task of an organization, `GET /v1/orgs/{org}/models` (`contracts/api/org-models.response.json`), and the change of a
// task's model, `PUT /v1/tasks/{task}/model {model_id}` (null: back to the person's default, `settings.model_id`).
// The client holds no list of models of its own: labels, order, availability and reasons are the hub's.
//
// - `parseOrgModels`: the answer checked like the other reads of the hub – the caller's `default` (`model_access` read
//   as text: the setting may also be `auto`), the models in the order of the catalog with their label, retirement day
//   and per access (`subscription`, `operator`, `api_key`, `platform`) whether it offers the model now and why not
//   (`not_offered`, `no_access`, `quota_used_up` with `until`, `not_preferred`: the person's access setting does not
//   use that access, `dfx_setting`: the person's settings for DFX access bar it), the hub's result for a picker (`state`, `until`,
//   `selectable`), and the models the provider withholds with their reason (`verified_organizations_only`,
//   `retired`). While the hub's feature `multi_agent` is on every model names its provider family (`provider_family`,
//   ADR-1027) and the list also holds the models of the relayed families (`openai`, `google`, from the hub's table);
//   the composer's agent field, the workgroup default and the task's model offer only the models of the chosen family
//   (`core/tasks/combination.ts`). A malformed model or withheld row is left out; an answer without the three parts is `unavailable` (a
//   hub of an older release has no such route and answers `not_found`). The hub stores the list before it is asked for
//   and names the time of its computation (`computed_at`, ADR-5092): null while it has stored none for the person yet,
//   absent from a hub of an older release; a value that is no time makes the answer `unavailable`.
// - `modelState` and `selectable`: what the pickers say of a model and whether it may be chosen, as the hub names them
//   (KONZEPT E-58: the client computes none of it) - `available`; `quota_used_up` with the earliest release, which may
//   be chosen because the task waits for the release (ADR-641 section 2, ADR-081 section 3); `dfx_setting`,
//   `not_preferred`,
//   `no_access` and `not_offered`, which may not be chosen because the start would fail `model_access_unavailable`.
// - `setTaskModel`: the change; the task row in the store follows (as `setTaskIdentity`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { putTasks } from '../store/slices/tasks';

/** The accesses of a model, in the order of the contract. */
export const MODEL_ACCESSES = ['subscription', 'operator', 'api_key', 'platform'] as const;
export type ModelAccessKind = (typeof MODEL_ACCESSES)[number];

export const ACCESS_REASONS = ['not_offered', 'no_access', 'quota_used_up', 'not_preferred', 'dfx_setting'] as const;
export type AccessReason = (typeof ACCESS_REASONS)[number];

export const MODEL_STATES = [
  'available',
  'quota_used_up',
  'dfx_setting',
  'not_preferred',
  'no_access',
  'not_offered',
] as const;
export type ModelStateKind = (typeof MODEL_STATES)[number];

export const WITHHELD_REASONS = ['verified_organizations_only', 'retired'] as const;
export type WithheldReason = (typeof WITHHELD_REASONS)[number];

export interface ModelAccess {
  readonly kind: ModelAccessKind;
  readonly available: boolean;
  readonly reason: AccessReason | null;
  /** The release of a used-up access (Unix ms), null when none is named. */
  readonly until: number | null;
}

export interface OfferedModel {
  readonly modelId: string;
  readonly label: string;
  /** The day the provider retires the model (`YYYY-MM-DD`), null when none is announced. */
  readonly retires: string | null;
  readonly available: boolean;
  /** The hub's result for a picker (module comment). */
  readonly state: ModelStateKind;
  /** For `quota_used_up` the earliest release (Unix ms), else null. */
  readonly until: number | null;
  readonly selectable: boolean;
  readonly access: readonly ModelAccess[];
  /** The provider family the hub names for the model (`provider_family`, ADR-1027); absent from an older hub. */
  readonly family?: string;
  /** The hub's result for a task without a pinned combination (`unpinned`, ADR-1027 amendment of 2026-12-31): named
   *  only for a model of DFX access alone, whose `state` says what a new task gets. */
  readonly unpinned?: UnpinnedResult;
}

export interface UnpinnedResult {
  readonly state: ModelStateKind;
  /** For `quota_used_up` the earliest release (Unix ms), else null. */
  readonly until: number | null;
  readonly selectable: boolean;
}

export interface WithheldModel {
  readonly modelId: string;
  readonly label: string;
  readonly reason: WithheldReason;
}

export interface OrgModels {
  readonly default: { readonly access: string; readonly modelId: string | null };
  readonly models: readonly OfferedModel[];
  readonly withheld: readonly WithheldModel[];
  /** When the hub computed the list (`computed_at`, Unix ms, ADR-5092): null while it has stored none for the person
   *  yet - the list is then empty -, absent from a hub of an older release. */
  readonly computedAt?: number | null;
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isOneOf = <T extends string>(list: readonly T[], value: unknown): value is T =>
  (list as readonly unknown[]).includes(value);
const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** An optional time of the hub as Unix ms: null for none, undefined when it is malformed. */
function moment(value: unknown): number | null | undefined {
  if (value === undefined || value === null) return null;
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? at : undefined;
}

/** One access of a model, or null when it is malformed. */
function modelAccess(value: unknown): ModelAccess | null {
  if (!isRecord(value) || !isOneOf(MODEL_ACCESSES, value.kind) || typeof value.available !== 'boolean') return null;
  const reason = value.reason ?? null;
  if (reason !== null && !isOneOf(ACCESS_REASONS, reason)) return null;
  const until = moment(value.until);
  if (until === undefined) return null;
  return { kind: value.kind, available: value.available, reason, until };
}

/** The `unpinned` of a model: undefined for none, null when it is malformed. The contract requires all three of its
 *  fields, so one without `until` is malformed too (a null `until` names no release). */
function unpinnedResult(value: unknown): UnpinnedResult | null | undefined {
  if (value === undefined) return undefined;
  if (!isRecord(value) || !isOneOf(MODEL_STATES, value.state) || typeof value.selectable !== 'boolean') return null;
  if (value.until === undefined) return null;
  const until = moment(value.until);
  return until === undefined ? null : { state: value.state, until, selectable: value.selectable };
}

/** One model of the list, or null when it or one of its accesses is malformed. */
export function offeredModel(value: unknown): OfferedModel | null {
  if (!isRecord(value) || !isText(value.model_id) || !isText(value.label)) return null;
  const retires = value.retires ?? null;
  if (retires !== null && (typeof retires !== 'string' || !DAY.test(retires))) return null;
  if (typeof value.available !== 'boolean' || !Array.isArray(value.access)) return null;
  if (!isOneOf(MODEL_STATES, value.state) || typeof value.selectable !== 'boolean') return null;
  const until = moment(value.until);
  if (until === undefined) return null;
  const access = value.access.map(modelAccess);
  if (!access.every((item) => item !== null)) return null;
  const unpinned = unpinnedResult(value.unpinned);
  if (unpinned === null) return null;
  const { model_id: modelId, label, available, state, selectable } = value;
  return {
    modelId,
    label,
    retires,
    available,
    state,
    until,
    selectable,
    access,
    ...(isText(value.provider_family) && { family: value.provider_family }),
    ...(unpinned !== undefined && { unpinned }),
  };
}

/** One withheld model, or null when it is malformed. */
export function withheldModel(value: unknown): WithheldModel | null {
  if (!isRecord(value) || !isText(value.model_id) || !isText(value.label)) return null;
  if (!isOneOf(WITHHELD_REASONS, value.reason)) return null;
  return { modelId: value.model_id, label: value.label, reason: value.reason };
}

/** The answer of `GET /v1/orgs/{org}/models` (module comment). */
export function parseOrgModels(body: unknown): OrgModels {
  if (!isRecord(body) || !isRecord(body.default) || !Array.isArray(body.models) || !Array.isArray(body.withheld)) {
    throw new HubError('unavailable', 200);
  }
  const { model_access: access, model_id: modelId } = body.default;
  if (!isText(access) || (modelId !== null && !isText(modelId))) throw new HubError('unavailable', 200);
  const computedAt = body.computed_at === undefined ? undefined : moment(body.computed_at);
  if (body.computed_at !== undefined && computedAt === undefined) throw new HubError('unavailable', 200);
  return {
    default: { access, modelId },
    models: body.models.map(offeredModel).filter((row) => row !== null),
    withheld: body.withheld.map(withheldModel).filter((row) => row !== null),
    ...(computedAt !== undefined && { computedAt }),
  };
}

/** `GET /v1/orgs/{org}/models`. */
export async function loadOrgModels(context: RequestsContext, org: string): Promise<OrgModels> {
  return parseOrgModels(await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/models`));
}

/** What a picker says of a model (module comment). */
export type ModelState =
  | { readonly kind: 'available' }
  | { readonly kind: 'quota_used_up'; readonly until: number | null }
  | { readonly kind: 'dfx_setting' | 'not_preferred' | 'no_access' | 'not_offered' };

/** The hub's `state` of the model with its `until` (module comment). */
export function modelState(model: OfferedModel): ModelState {
  if (model.state === 'quota_used_up') return { kind: 'quota_used_up', until: model.until };
  return { kind: model.state };
}

/** The model may be chosen for a task: the hub's `selectable`. */
export const selectable = (model: OfferedModel): boolean => model.selectable;

/** The label the hub gives `modelId` (a model of the list or a withheld one), or null when the list has none. */
export function modelLabel(list: OrgModels | null, modelId: string): string | null {
  const found =
    list?.models.find((item) => item.modelId === modelId) ?? list?.withheld.find((item) => item.modelId === modelId);
  return found?.label ?? null;
}

/** `PUT /v1/tasks/{task}/model` (null: the person's default); the task row in the store follows. */
export async function setTaskModel(context: RequestsContext, task: string, modelId: string | null): Promise<void> {
  const generation = context.store.generation;
  const answer = await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task)}/model`, {
    body: { model_id: modelId },
  });
  if (!isRecord(answer)) throw new HubError('unavailable', 200);
  const row = context.store.getState().tasks.tasks[task];
  if (row !== undefined && context.store.generation === generation) {
    // the pinned combination names the model as well (ADR-1027): it follows the change
    const pinned = isRecord(row.combination) ? { combination: { ...row.combination, model_id: modelId } } : {};
    putTasks(context.store, [{ ...row, model_id: modelId, ...pinned }]);
  }
}
