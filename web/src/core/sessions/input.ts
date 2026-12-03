// Text messages to a local session (KONZEPT E-46 and E-47, ADR-308 sections 6 and 8): its starter writes in the chat;
// each message is one `session.input` event – a `wg` event of the user naming the task and the session, sealed like a
// prompt (`sealWg`) – sent with `POST /v1/sessions/{session}/input {event}`. The starter's agent on the starter's own
// computer (`agent-platform local bridge`) writes the text into the tmux session and presses Enter. No keystrokes and no terminal recording: what the browser shows of a
// local session is its text log (`session.output`, `session.tool`).
import type { SessionEntry, TaskRow } from '../store/slices/tasks';
import type { TasksContext } from '../tasks/pull';
import { sealWg } from '../tasks/send';

/** At most this many characters per message (`contracts/events/session.input.json`). */
export const INPUT_MAX = 4096;

const ENDED: ReadonlySet<string> = new Set(['stopped', 'failed']);

/**
 * Whether `main` is a local session, whether it still lives (the hub refuses prompts to it then, `session_local`) and
 * whether `userId` may write to it now: its starter, while it lives.
 */
export function localSession(
  main: SessionEntry | null,
  userId: string | null,
): { readonly local: boolean; readonly live: boolean; readonly typing: boolean } {
  const local = main !== null && main.row.local_session === true;
  const live = local && !ENDED.has(main.row.state);
  const typing = live && userId !== null && main.row.triggered_by === userId;
  return { local, live, typing };
}

/** Whether `text` can be sent as a message: not blank and at most `INPUT_MAX` characters. */
export const inputSendable = (text: string): boolean => text.trim() !== '' && text.length <= INPUT_MAX;

/** Seals `text` as a `session.input` event of `session` of `task` and sends it. */
export async function sendInput(
  context: TasksContext,
  task: Pick<TaskRow, 'org_id' | 'wg_id' | 'task_id'>,
  session: string,
  text: string,
): Promise<void> {
  const event = await sealWg(context, task.org_id, task.wg_id, task.task_id, 'session.input', { text }, session);
  await context.client.request('POST', `/v1/sessions/${encodeURIComponent(session)}/input`, { body: { event } });
}
