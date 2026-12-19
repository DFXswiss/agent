// What the chat does (06-web.md section 5.2, 03-api.md section 4.6):
//
// - `loadChat`: the task row with its sessions (`GET /v1/tasks/{task}`) and the newest page of the task's chat events
//   (`GET /v1/scopes/{wg}/events?task=…&before=…`, `core/tasks/pages.ts`: again only when the reader skipped bulk
//   events of the task meanwhile; live events arrive over the channel); `loadEarlierChat` reads the next older page
//   ("Earlier"), `chatList` names the list for `selectPages` (06-web.md section 5.2, ADR-086 section 1);
// - `sendPrompt`: a further `prompt` (`POST /v1/tasks/{task}/prompts`; the hub resumes or restarts the main session,
//   section 4.6.3). After a failure a retry can fix, the sealed event is kept and the unchanged text re-sends it;
// - `controlSession`: `interrupt` (Stop) or `stop` (End session) of a session (`POST /v1/sessions/{id}/control`);
// - `closeTask`: `POST /v1/tasks/{task}/close`, the answer's task row into the store.
//
// The rights (`task:write` = `wg:write` on the task's workgroup) are checked by the UI before it offers a control
// (section 1: not rendered without the right) and again by the hub.
import type { PlatformConfig } from '../config/check';
import type { AttachmentRef } from '../crypto/attachment';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { show } from '../store/focus';
import { keepPrompt, setLoad } from '../store/slices/chat';
import { boundaryOf } from '../store/slices/pages';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import { loadEarlier, openNewest, type PagedList, pagesKey, selectPages } from '../tasks/pages';
import type { TasksContext } from '../tasks/pull';
import { loadTask, prepareFollowUp, sendErrorCode, sendFollowUp } from '../tasks/send';
import { loadRemoved, loadRemovedBelow } from './removed';
import { chatQuery } from './timeline';

export { CHAT_KINDS } from './timeline';

/** Failures after which the same sealed prompt is sent again (the composer of the home screen uses the same set). */
export const RETRYABLE: ReadonlySet<string> = new Set(['unavailable', 'rate_limited']);

export type ControlAction = 'interrupt' | 'stop';

/** The paged chat events of a task (with `session`: of one session, the session chat), for a hub with the
 *  configuration `config` (its feature kinds, `chatKinds` of `timeline.ts`). */
export function chatList(
  org: string,
  wg: string,
  task: string,
  session?: string,
  config: PlatformConfig | null = null,
): PagedList {
  return { org, scope: wg, query: chatQuery(task, session, config) };
}

/**
 * A mounted chat view (task or session chat): its task/session counts as shown for the event reader (`focus.ts`), its
 * newest page is read, and read again after the live channel's `resync`. The returned function ends the view.
 * The placeholders of the task's removed events (`removed.ts`, the owner's decision of 2026-12-15) are read after the
 * newest page, down to the chat's floor only, and read again after every refresh, so the chat shows what the hub holds.
 */
export function openChat(context: TasksContext, list: PagedList): () => void {
  const release = show(context.store, {
    scope: list.scope,
    key: pagesKey(list),
    ...(list.query.task !== undefined && { task: list.query.task }),
    ...(list.query.session !== undefined && { session: list.query.session }),
    refresh: () => openNewest(context, list, true).then(() => placeholders(context, list)),
  });
  void openNewest(context, list).then(() => placeholders(context, list));
  return release;
}

/** The chat's floor: the oldest scope seq it shows (0: every event, `boundaryOf`). */
const floorOf = (context: TasksContext, list: PagedList): number =>
  boundaryOf(context.store.getState().pages[pagesKey(list)]);

/** Reads the placeholders of the list's task at or above the chat's floor (none for a list without a task). */
const placeholders = (context: TasksContext, list: PagedList): Promise<void> =>
  list.query.task === undefined
    ? Promise.resolve()
    : loadRemoved(context, list.scope, list.query.task, floorOf(context, list));

/** Reads the next older page of the chat (06-web.md section 5.2: "Earlier") and the placeholders of the range it adds. */
export async function loadEarlierChat(context: TasksContext, list: PagedList): Promise<void> {
  const above = floorOf(context, list);
  await loadEarlier(context, list);
  if (list.query.task !== undefined) {
    await loadRemovedBelow(context, list.scope, list.query.task, above, floorOf(context, list));
  }
}

/** Loads the task and the newest page of its chat events; the load state is kept per task in the `chat` slice. */
export async function loadChat(context: TasksContext, task: string): Promise<TaskRow | null> {
  const generation = context.store.generation;
  setLoad(context.store, task, 'loading');
  // an answer after a sign-out writes nothing into the next person's store
  const current = () => context.store.generation === generation;
  try {
    const row = await loadTask(context, task);
    if (!current()) return row;
    const list = chatList(row.org_id, row.wg_id, task, undefined, context.store.getState().config.config);
    await openNewest(context, list);
    if (!current()) return row;
    const page = selectPages(list)(context.store.getState());
    if (page.status === 'error') throw new HubError(page.code!, 0);
    setLoad(context.store, task, 'ready');
    return row;
  } catch (error) {
    if (current()) setLoad(context.store, task, 'error', sendErrorCode(error));
    return null;
  }
}

/** Sends `text` with the files it names (ADR-109) as a further prompt of `task`; returns the session the hub routed it
 *  to. */
export async function sendPrompt(
  context: TasksContext,
  task: TaskRow,
  text: string,
  attachments: readonly AttachmentRef[] = [],
): Promise<string> {
  return (await sendPromptEvent(context, task, text, attachments)).session;
}

/** `sendPrompt`, answering also the ID of the stored prompt event: the writing client names whom the prompt mentions
 *  to the hub by it (ADR-906 section 9, `core/work/watchers.ts` `postMentions`). */
export async function sendPromptEvent(
  context: TasksContext,
  task: TaskRow,
  text: string,
  attachments: readonly AttachmentRef[] = [],
): Promise<{ readonly session: string; readonly eventId: string | null }> {
  const kept = context.store.getState().chat.kept[task.task_id];
  const objects = attachments.map((ref) => ref.object);
  const same = kept !== undefined && kept.text === text && kept.attachments.join() === objects.join();
  const event = same ? kept.event : await prepareFollowUp(context, task, text, attachments);
  keepPrompt(context.store, task.task_id, { text, attachments: objects, event });
  try {
    const session = await sendFollowUp(context, task, event);
    keepPrompt(context.store, task.task_id, null);
    const header = isRecord(event) && isRecord(event.header) ? event.header : null;
    return { session, eventId: header !== null && typeof header.id === 'string' ? header.id : null };
  } catch (error) {
    if (!RETRYABLE.has(sendErrorCode(error))) keepPrompt(context.store, task.task_id, null);
    throw error;
  }
}

export async function controlSession(context: TasksContext, session: string, action: ControlAction): Promise<void> {
  await context.client.request('POST', `/v1/sessions/${encodeURIComponent(session)}/control`, { body: { action } });
}

export async function closeTask(context: TasksContext, task: string): Promise<void> {
  const generation = context.store.generation;
  const answer = await context.client.request('POST', `/v1/tasks/${encodeURIComponent(task)}/close`, { body: {} });
  if (!isRecord(answer) || !isTaskRow(answer.task)) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return;
  putTasks(context.store, [answer.task]);
}
