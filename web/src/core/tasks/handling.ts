// How a task is handled (ADR-1012, 06-web.md section 8.6, 03-api.md section 4.15a; feature switch `task_handling`):
// `todo` (only the task, nothing starts), `session` (one session works on it) or `orchestrator` (a main session that
// coordinates and writes no code itself). The hub stores the choice on the task (`task_row.handling`) and the role
// models and the preselected handling of an organization (`GET`/`PUT /v1/orgs/{org}/task-handling`); the client keeps
// no copy of either: every value shown is the hub's answer of that read.
//
// - `taskHandling`: the handling of a row as the hub names it (null for a row of an older hub or a value not of the
//   three); `HANDLING_COLUMN` and `handlingFilter` are the overview's column and filter of it (applied to the hub's
//   rows in the browser, like the table's other column filters, `table.ts`); `viewColumns` leaves the column out of
//   a saved view (no column of the contract's `view_column`).
// - `parseOrgHandling`/`loadOrgHandling`/`saveOrgHandling`: the organization's setting, checked like every read of the
//   hub (a malformed answer is `unavailable`); `fieldsOf` names the fields a `params_invalid` points at
//   (`detail.pointers`, 03-api.md section 1).
// - `setTaskHandling`: `PUT /v1/tasks/{task}/handling`; the answer's row enters the store. `handlingRefusal` names the
//   hub's reason of a refusal (`running`, `closed`, `orchestrator`, `analysis`, `started`: `todo` for a task that
//   already had a main session, and `profile`: `orchestrator` for a task on another agent program, ADR-1012 section 7)
//   for the words of the task page.
// - `todoMeta`: the composer's "To-do only", the prompt as a captured task's title and description.
// - `prepareStarted`: the capture form's "One session" / "Orchestrator session": the captured task's sealed `task.meta`
//   and its first `prompt` (title and description, `startPrompt`) with `handling` – a task with its prompt, sent like
//   the composer's (`sendTask`).
import { uuid7 } from '../encoding/ids';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import { COMBINATION_UNAVAILABLE } from './combination';
import { compactionField } from './compaction';
import { codePoints, stripped } from './fields';
import type { TasksContext } from './pull';
import { type PreparedTask, sealWg, SendError } from './send';
import type { ColumnFilter, TableConfig } from './table';
import {
  DESCRIPTION_MAX,
  type MetaInput,
  metaBody,
  sealedBody,
  startPrompt,
  type Urgency,
  writerState,
} from './tickets';
import { deriveTitle } from './title';
import { STATE_COLUMN } from './workStates';

/** The feature switch of the hub (`GET /v1/config` `features.task_handling`) and its checks, kept with the other
 *  switches (`core/work/features.ts`: a route and a navigation entry read them without this module). */
export { TASK_HANDLING, taskHandlingOff, taskHandlingOn } from '../work/features';

/** The three ways, in the order the dialogs offer them. */
export const HANDLINGS = ['todo', 'session', 'orchestrator'] as const;
export type Handling = (typeof HANDLINGS)[number];

/** The choice the change on the task page starts from for a row that names no handling (an older hub's row). */
export const FIRST_CHOICE: Handling = 'session';

export const isHandling = (value: unknown): value is Handling => (HANDLINGS as readonly unknown[]).includes(value);

/** The handling of a row as the hub names it; null for a row of an older hub or an unknown value. */
export const taskHandling = (row: TaskRow): Handling | null => (isHandling(row.handling) ? row.handling : null);

/** The overview's column and filter of the handling. */
export const HANDLING_COLUMN = 'handling';

/** The filter of the overview for one handling ("" for any: none). */
export const handlingFilter = (value: string): ColumnFilter => ({
  column: HANDLING_COLUMN,
  kind: 'options',
  values: isHandling(value) ? [value] : [],
});

/**
 * The table settings a saved view keeps: without the column of the handling, which is no column of the contract's
 * `view_column` (a view with it would be refused); its filter is no field or range filter, so a view never keeps it.
 */
export function viewColumns(config: TableConfig): Pick<TableConfig, 'columns' | 'widths' | 'titles'> {
  // nor the column of the task state (`STATE_COLUMN` of `./workStates`, the page's own): its width is the page's too
  const pageOnly = (column: string) => column === HANDLING_COLUMN || column === STATE_COLUMN;
  const kept = <T>(record: Readonly<Record<string, T>>): Record<string, T> =>
    Object.fromEntries(Object.entries(record).filter(([column]) => !pageOnly(column)));
  return {
    columns: config.columns.filter((column) => !pageOnly(column)),
    widths: kept(config.widths),
    titles: kept(config.titles),
  };
}

/** The handling a filter set chooses ("" when none). */
export function chosenHandling(filters: readonly ColumnFilter[]): string {
  const found = filters.find((filter) => filter.column === HANDLING_COLUMN);
  return found?.kind === 'options' ? (found.values[0] ?? '') : '';
}

// --- the organization's setting ---

/** The one working mode that may be preselected for a new task (KONZEPT E-32, ADR-1417). */
export const COORDINATOR = 'coordinator';

/** The values of the setting. */
export interface HandlingSettings {
  readonly orchestratorModel: string;
  readonly executorModel: string;
  readonly sessionModel: string;
  readonly defaultHandling: Handling;
  /** The working modes a new task starts with ticked (ADR-1417 addendum "The default is a setting"); absent where the
   *  hub is older than the field: then none is preselected, and none is sent with a save. */
  readonly defaultModes?: readonly string[];
}

export const SETTING_FIELDS = [
  'orchestratorModel',
  'executorModel',
  'sessionModel',
  'defaultHandling',
  'defaultModes',
] as const;
export type SettingField = (typeof SETTING_FIELDS)[number];

/** The name of each field in the hub's answer and request. */
export const WIRE_NAMES: Readonly<Record<SettingField, string>> = {
  orchestratorModel: 'orchestrator_model',
  executorModel: 'executor_model',
  sessionModel: 'session_model',
  defaultHandling: 'default_handling',
  defaultModes: 'default_modes',
};

/** The answer of `GET /v1/orgs/{org}/task-handling`. */
export interface OrgHandling {
  readonly settings: HandlingSettings;
  readonly defaults: HandlingSettings;
  /** Whether the organization has a row of its own (else `settings` are the defaults). */
  readonly stored: boolean;
  /** When the row was set (Unix ms), null without one. */
  readonly setAt: number | null;
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';

const isTexts = (value: unknown): value is string[] => Array.isArray(value) && value.every(isText);

/** The values of the hub, or null when one is missing or malformed (`default_modes` may be missing: an older hub). */
function settingsOf(value: unknown): HandlingSettings | null {
  if (!isRecord(value)) return null;
  const { orchestrator_model: orchestrator, executor_model: executor, session_model: session } = value;
  if (!isText(orchestrator) || !isText(executor) || !isText(session) || !isHandling(value.default_handling))
    return null;
  const modes = value.default_modes;
  if (modes !== undefined && !isTexts(modes)) return null;
  return {
    orchestratorModel: orchestrator,
    executorModel: executor,
    sessionModel: session,
    defaultHandling: value.default_handling,
    ...(modes !== undefined && { defaultModes: modes }),
  };
}

/** The answer of the setting's routes (module comment). */
export function parseOrgHandling(body: unknown): OrgHandling {
  if (!isRecord(body) || typeof body.stored !== 'boolean') throw new HubError('unavailable', 200);
  const settings = settingsOf(body.settings);
  const defaults = settingsOf(body.defaults);
  const setAt = body.set_at === null ? null : typeof body.set_at === 'string' ? Date.parse(body.set_at) : NaN;
  if (settings === null || defaults === null || (setAt !== null && !Number.isFinite(setAt)))
    throw new HubError('unavailable', 200);
  return { settings, defaults, stored: body.stored, setAt };
}

const settingPath = (org: string) => `/v1/orgs/${encodeURIComponent(org)}/task-handling`;

/** `GET /v1/orgs/{org}/task-handling` (a member of the organization). */
export async function loadOrgHandling(context: RequestsContext, org: string): Promise<OrgHandling> {
  return parseOrgHandling(await context.client.request('GET', settingPath(org)));
}

/** `PUT /v1/orgs/{org}/task-handling` with every value the setting has (an admin); the answer is the setting as stored. */
export async function saveOrgHandling(
  context: RequestsContext,
  org: string,
  settings: HandlingSettings,
): Promise<OrgHandling> {
  const body = Object.fromEntries(
    SETTING_FIELDS.filter((field) => settings[field] !== undefined).map((field) => [
      WIRE_NAMES[field],
      settings[field],
    ]),
  );
  return parseOrgHandling(await context.client.request('PUT', settingPath(org), { body }));
}

/** The fields a refusal points at (`detail.pointers` of `params_invalid`/`request_invalid`), in the form's order. */
export function fieldsOf(error: unknown): SettingField[] {
  const pointers =
    error instanceof HubError && isRecord(error.detail) && Array.isArray(error.detail.pointers)
      ? error.detail.pointers
      : [];
  return SETTING_FIELDS.filter((field) => pointers.includes(`/${WIRE_NAMES[field]}`));
}

// --- the task ---

/** The hub's reasons of a refused change of a task's handling. */
export const REFUSALS = ['running', 'closed', 'orchestrator', 'analysis', 'started', 'profile'] as const;
export type Refusal = (typeof REFUSALS)[number];

/** The hub's reason of a refused change (`409 conflict`, `403 forbidden` with `detail.reason`; `409
 *  combination_unavailable` with `profile`: a task on the third agent program never becomes an orchestrator task,
 *  ADR-1012 section 7), else null. */
export function handlingRefusal(error: unknown): Refusal | null {
  if (!(error instanceof HubError) || !isRecord(error.detail)) return null;
  const reason = error.detail.reason;
  if (reason === 'profile') return error.code === COMBINATION_UNAVAILABLE ? 'profile' : null;
  return (REFUSALS as readonly unknown[]).includes(reason) ? (reason as Refusal) : null;
}

/** `PUT /v1/tasks/{task}/handling`; the answer's row enters the store (not after a sign-out). */
export async function setTaskHandling(context: RequestsContext, task: string, handling: Handling): Promise<TaskRow> {
  const generation = context.store.generation;
  const answer = await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task)}/handling`, {
    body: { handling },
  });
  if (!isRecord(answer) || !isTaskRow(answer.task) || answer.task.task_id !== task) {
    throw new HubError('unavailable', 200);
  }
  if (context.store.generation === generation) putTasks(context.store, [answer.task]);
  return answer.task;
}

/**
 * The sealed fields of the composer's "To-do only" (a captured task, no prompt): the prompt's title (`deriveTitle`) and
 * the prompt as the description when it says more than the title; `size_exceeded` for a prompt longer than a
 * description may be.
 */
export function todoMeta(prompt: string): MetaInput {
  const title = deriveTitle(prompt);
  const description = stripped(prompt) === title ? '' : prompt;
  if (codePoints(stripped(description)) > DESCRIPTION_MAX) throw new SendError('size_exceeded');
  return { title, description, githubOrg: '', githubRepo: '' };
}

/** The capture form's task with its first prompt (module comment); keep it to retry with the same IDs. */
export async function prepareStarted(
  context: TasksContext,
  input: {
    readonly org: string;
    readonly wg: string;
    readonly meta: MetaInput;
    readonly handling: Exclude<Handling, 'todo'>;
    readonly urgency?: Urgency;
    readonly assigneeId?: string | null;
    readonly topicId?: string | null;
    /** Whether the task's sessions compact earlier (ADR-5798); on when left out. */
    readonly earlyCompaction?: boolean;
  },
): Promise<PreparedTask> {
  writerState(context, input.org, input.wg);
  const meta = metaBody(input.meta);
  const taskId = uuid7(context.now());
  const text = startPrompt(meta);
  const sealedMeta = await sealWg(context, input.org, input.wg, taskId, 'task.meta', sealedBody(meta, false));
  const prompt = await sealWg(context, input.org, input.wg, taskId, 'prompt', { text, attachments: [] });
  return {
    org: input.org,
    wg: input.wg,
    taskId,
    prompt: text,
    attachments: [],
    title: meta.title,
    body: {
      task_id: taskId,
      wg_id: input.wg,
      events: [sealedMeta, prompt],
      handling: input.handling,
      ...compactionField(input.earlyCompaction ?? true),
      ...(input.urgency !== undefined && { urgency: input.urgency }),
      ...(input.assigneeId != null && { assignee_id: input.assigneeId }),
      ...(input.topicId != null && { topic_id: input.topicId }),
    },
  };
}
