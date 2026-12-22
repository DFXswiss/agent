// Working modes of a task (ADR-098 sections 1-3, KOR-75; 03-api.md section 4.15): a named way of working a person
// chooses for a task – never on by itself (the one preselection, `coordinator` while `coordinator_default` is on, is
// the person's choice, ADR-1417), never remembered from earlier tasks (E-32), always revocable.
//
// - `catalogueEntry(value)`: the fields the web uses of an entry of `GET /v1/modes` (`contracts/modes/mode.json`),
//   else null; `loadModes`: the catalogue once into the `modes` slice (again after a failure where asked to).
// - `taskModes(row)`: the modes that are on for a task (`task_row.modes`; absent from hubs before KOR-75: none);
//   malformed items are left out. `newestMode`: the one switched on last (the notice line of the task page). The mode
//   `coordinator` names the pull requests whose process the hub handed back to the session (`handed_back`, ADR-1417).
// - `modeTitle` / `modeSummary`: the text of the user's language, the name where the catalogue does not know it.
// - `missingNeeds(catalogue, chosen, name)`: the modes the hub names in `needs_all` of `name` (every mode it needs,
//   directly or through another – the hub computes it, E-58) that are not chosen; `withNeeds`: the choice with `name`
//   and those – nothing is switched on implicitly, the web offers it as one step (E-05).
// - `switchModeOn` / `switchModeOff`: `PUT` (body `{}`) / `DELETE /v1/tasks/{task}/modes/{mode}` (writers of the
//   workgroup); the task row in the store follows. `neededModes(error, …)`: what a `409 mode_needs` asks for – the
//   modes the hub names in `detail.modes`, else the modes of the entry's `needs_all` that are off.
import type { Locale } from '../i18n/locale';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { setModes } from '../store/slices/modes';
import { putTasks, type TaskRow } from '../store/slices/tasks';

export const MODE_NAME_RE = /^[a-z][a-z0-9_]{0,31}$/;
export const MODE_WAYS = ['web', 'tool', 'sentence', 'inherited'] as const;
export type ModeWay = (typeof MODE_WAYS)[number];

/** A title or summary per language. */
export interface ModeTexts {
  readonly de: string;
  readonly en: string;
}

/** The fields of a catalogue entry the web uses. */
export interface ModeEntry {
  readonly name: string;
  readonly version: number;
  readonly title: ModeTexts;
  readonly summary: ModeTexts;
  /** Every mode it requires, directly or through another, in the hub's order (`needs_all`). */
  readonly needsAll: readonly string[];
}

/** `task_mode` of the contracts: a mode that is on for a task. */
export interface TaskMode {
  readonly mode: string;
  readonly version: number;
  readonly chosen_by: string;
  readonly way: ModeWay;
  readonly origin_task: string | null;
  readonly changed_at: string;
  /** `coordinator` only: the pull requests whose process the hub handed back to the session (ADR-1417, the job
   *  `hand_back`); absent while there is none. */
  readonly handed_back?: readonly HandedBack[];
}

/** A pull request of the task the hub does not coordinate, whose process went back to the session. */
export interface HandedBack {
  readonly repo: string;
  readonly number: number;
}

/** The well-formed entries of `handed_back`; malformed ones are left out. */
function handedBackOf(value: unknown): readonly HandedBack[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter((item): item is Record<string, unknown> => isRecord(item))
    .filter((item) => isText(item.repo) && Number.isSafeInteger(item.number) && (item.number as number) >= 1)
    .map((item) => ({ repo: item.repo as string, number: item.number as number }));
}

export const isModeName = (value: unknown): value is string => typeof value === 'string' && MODE_NAME_RE.test(value);
const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isVersion = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 1;
const isTexts = (value: unknown): value is ModeTexts => isRecord(value) && isText(value.de) && isText(value.en);
const isWay = (value: unknown): value is ModeWay => MODE_WAYS.includes(value as ModeWay);

/** A well-formed catalogue entry (its web fields), else null. */
export function catalogueEntry(value: unknown): ModeEntry | null {
  if (!isRecord(value)) return null;
  const { name, version, title, summary, needs_all: needsAll } = value;
  if (!isModeName(name) || !isVersion(version) || !isTexts(title) || !isTexts(summary)) return null;
  if (!Array.isArray(needsAll) || !needsAll.every(isModeName)) return null;
  const texts = (item: ModeTexts): ModeTexts => ({ de: item.de, en: item.en });
  return { name, version, title: texts(title), summary: texts(summary), needsAll };
}

/** A well-formed `task_mode`, else null. */
export function taskModeOf(value: unknown): TaskMode | null {
  if (!isRecord(value)) return null;
  const { mode, version, chosen_by: chosenBy, way, origin_task: origin, changed_at: changedAt } = value;
  if (!isModeName(mode) || !isVersion(version) || !isText(chosenBy) || !isWay(way)) return null;
  if (!(origin === null || isText(origin)) || !isText(changedAt) || Number.isNaN(Date.parse(changedAt))) return null;
  const found = { mode, version, chosen_by: chosenBy, way, origin_task: origin, changed_at: changedAt };
  const handed = handedBackOf(value.handed_back);
  return handed.length > 0 ? { ...found, handed_back: handed } : found;
}

/** The modes that are on for a task (module comment). */
export function taskModes(row: TaskRow): readonly TaskMode[] {
  if (!Array.isArray(row.modes)) return [];
  return row.modes.map(taskModeOf).filter((item): item is TaskMode => item !== null);
}

/** The mode switched on last, null without one. */
export function newestMode(modes: readonly TaskMode[]): TaskMode | null {
  let newest: TaskMode | null = null;
  for (const item of modes) {
    if (newest === null || Date.parse(item.changed_at) > Date.parse(newest.changed_at)) newest = item;
  }
  return newest;
}

export const modeEntry = (catalogue: readonly ModeEntry[], name: string): ModeEntry | undefined =>
  catalogue.find((entry) => entry.name === name);

/** The title in `locale`, the name when the catalogue does not list the mode. */
export function modeTitle(catalogue: readonly ModeEntry[], name: string, locale: Locale): string {
  return modeEntry(catalogue, name)?.title[locale] ?? name;
}

/** The summary in `locale`, null when the catalogue does not list the mode. */
export function modeSummary(catalogue: readonly ModeEntry[], name: string, locale: Locale): string | null {
  return modeEntry(catalogue, name)?.summary[locale] ?? null;
}

/** The modes the hub names in `needs_all` of `name` that `chosen` lacks, in the hub's order. */
export function missingNeeds(catalogue: readonly ModeEntry[], chosen: readonly string[], name: string): string[] {
  return (modeEntry(catalogue, name)?.needsAll ?? []).filter((need) => !chosen.includes(need));
}

/** `chosen` with `name` and every mode it needs (one step, E-05). */
export function withNeeds(catalogue: readonly ModeEntry[], chosen: readonly string[], name: string): string[] {
  return [...new Set([...chosen, ...missingNeeds(catalogue, chosen, name), name])];
}

/**
 * `GET /v1/modes` into the `modes` slice, unless it is loaded or loading, or failed before and `again` is false (the
 * rows of a list do not ask again after a failure); entries off the contract are left out.
 */
export async function loadModes(context: RequestsContext, again = true): Promise<void> {
  const { store } = context;
  const { status } = store.getState().modes;
  if (status === 'loading' || status === 'ready' || (status === 'error' && !again)) return;
  const generation = store.generation;
  setModes(store, { status: 'loading', catalogue: [] });
  let catalogue: ModeEntry[] | null;
  try {
    const answer = await context.client.request('GET', '/v1/modes');
    const listed: unknown[] = isRecord(answer) && Array.isArray(answer.modes) ? answer.modes : [];
    catalogue = listed.map(catalogueEntry).filter((entry): entry is ModeEntry => entry !== null);
  } catch {
    catalogue = null;
  }
  // an answer after a sign-out writes nothing into the next user's store
  if (store.generation !== generation) return;
  setModes(store, catalogue === null ? { status: 'error', catalogue: [] } : { status: 'ready', catalogue });
}

/** Replaces the modes of the stored task row (when it is still the same user's store). */
function follow(context: RequestsContext, generation: number, task: string, change: (modes: TaskMode[]) => TaskMode[]) {
  const row = context.store.getState().tasks.tasks[task];
  if (row === undefined || context.store.generation !== generation) return;
  putTasks(context.store, [{ ...row, modes: change([...taskModes(row)]) }]);
}

/** `PUT /v1/tasks/{task}/modes/{mode}`: the mode is on (an answer off the contract leaves the row to the live frame). */
export async function switchModeOn(context: RequestsContext, task: string, mode: string): Promise<void> {
  const generation = context.store.generation;
  const answer = await context.client.request(
    'PUT',
    `/v1/tasks/${encodeURIComponent(task)}/modes/${encodeURIComponent(mode)}`,
    { body: {} },
  );
  const on = isRecord(answer) ? taskModeOf(answer.mode) : null;
  if (on === null) return;
  follow(context, generation, task, (modes) => [...modes.filter((item) => item.mode !== on.mode), on]);
}

/** `DELETE /v1/tasks/{task}/modes/{mode}`: the mode is off (also when it was off already). */
export async function switchModeOff(context: RequestsContext, task: string, mode: string): Promise<void> {
  const generation = context.store.generation;
  await context.client.request('DELETE', `/v1/tasks/${encodeURIComponent(task)}/modes/${encodeURIComponent(mode)}`);
  follow(context, generation, task, (modes) => modes.filter((item) => item.mode !== mode));
}

/** The modes a `409 mode_needs` asks for (module comment); empty for any other failure. */
export function neededModes(
  error: unknown,
  catalogue: readonly ModeEntry[],
  active: readonly string[],
  name: string,
): string[] {
  if (!(error instanceof HubError) || error.code !== 'mode_needs') return [];
  const named = isRecord(error.detail) && Array.isArray(error.detail.modes) ? error.detail.modes : [];
  const valid = named.filter(isModeName);
  return valid.length > 0 ? valid : missingNeeds(catalogue, active, name);
}
