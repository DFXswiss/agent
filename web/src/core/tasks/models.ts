// The model of a task (ADR-641, 06-web.md sections 4.1 and 5.2b): the one list of the models a person may choose for a
// task of an organization, `GET /v1/orgs/{org}/models` (`contracts/api/org-models.response.json`), and the change of a
// task's model, `PUT /v1/tasks/{task}/model {model_id}` (null: back to the person's default, `settings.model_id`).
// The client holds no list of models of its own: labels, order, availability and reasons are the hub's.
//
// - `parseOrgModels`: the answer checked like the other reads of the hub – the caller's `default` (`model_access` read
//   as text: the setting may also be `auto`), the models in the order of the catalog with their label, retirement day
//   and per access (`subscription`, `operator`, `api_key`, `platform`) whether it offers the model now and why not
//   (`not_offered`, `no_access`, `quota_used_up` with `until`), and the models the provider withholds with their reason
//   (`verified_organizations_only`, `retired`). A malformed model or withheld row is left out; an answer without the
//   three parts is `unavailable` (a hub of an older release has no such route and answers `not_found`).
// - `modelState`: what the pickers say of a model and whether it may be chosen. A model an access offers now is
//   `available`. A model whose accesses are only used up for now (`quota_used_up`) may be chosen: the task waits for
//   the release (ADR-641 section 2, ADR-081 section 3); its earliest `until` is shown. A model no access of the person
//   can serve (`no_access`, `not_offered` on every access) may not be chosen: the start would fail
//   `model_access_unavailable`; the reason shown is `no_access` when an access would offer it but the person has none,
//   else `not_offered`.
// - `setTaskModel`: the change; the task row in the store follows (as `setTaskIdentity`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { putTasks } from '../store/slices/tasks';

/** The accesses of a model, in the order of the contract. */
export const MODEL_ACCESSES = ['subscription', 'operator', 'api_key', 'platform'] as const;
export type ModelAccessKind = (typeof MODEL_ACCESSES)[number];

export const ACCESS_REASONS = ['not_offered', 'no_access', 'quota_used_up'] as const;
export type AccessReason = (typeof ACCESS_REASONS)[number];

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
  readonly access: readonly ModelAccess[];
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
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isOneOf = <T extends string>(list: readonly T[], value: unknown): value is T =>
  (list as readonly unknown[]).includes(value);
const DAY = /^\d{4}-\d{2}-\d{2}$/;

/** One access of a model, or null when it is malformed. */
function modelAccess(value: unknown): ModelAccess | null {
  if (!isRecord(value) || !isOneOf(MODEL_ACCESSES, value.kind) || typeof value.available !== 'boolean') return null;
  const reason = value.reason ?? null;
  if (reason !== null && !isOneOf(ACCESS_REASONS, reason)) return null;
  const until = value.until ?? null;
  const at = typeof until === 'string' ? Date.parse(until) : NaN;
  if (until !== null && !Number.isFinite(at)) return null;
  return { kind: value.kind, available: value.available, reason, until: until === null ? null : at };
}

/** One model of the list, or null when it or one of its accesses is malformed. */
export function offeredModel(value: unknown): OfferedModel | null {
  if (!isRecord(value) || !isText(value.model_id) || !isText(value.label)) return null;
  const retires = value.retires ?? null;
  if (retires !== null && (typeof retires !== 'string' || !DAY.test(retires))) return null;
  if (typeof value.available !== 'boolean' || !Array.isArray(value.access)) return null;
  const access = value.access.map(modelAccess);
  if (!access.every((item) => item !== null)) return null;
  return { modelId: value.model_id, label: value.label, retires, available: value.available, access };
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
  return {
    default: { access, modelId },
    models: body.models.map(offeredModel).filter((row) => row !== null),
    withheld: body.withheld.map(withheldModel).filter((row) => row !== null),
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
  | { readonly kind: 'no_access' | 'not_offered' };

export function modelState(model: OfferedModel): ModelState {
  // `available`: at least one access offers the model now (the hub's summary of its accesses)
  if (model.available) return { kind: 'available' };
  const used = model.access.filter((item) => item.reason === 'quota_used_up');
  if (used.length > 0) {
    const times = used.map((item) => item.until).filter((until) => until !== null);
    return { kind: 'quota_used_up', until: times.length === 0 ? null : Math.min(...times) };
  }
  return { kind: model.access.some((item) => item.reason === 'no_access') ? 'no_access' : 'not_offered' };
}

/** The model may be chosen for a task: an access offers it now, or offers it once its quota is free again. */
export const selectable = (model: OfferedModel): boolean => {
  const kind = modelState(model).kind;
  return kind === 'available' || kind === 'quota_used_up';
};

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
    putTasks(context.store, [{ ...row, model_id: modelId }]);
  }
}
