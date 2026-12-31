// "Fix conflicts" (KOR-48, ADR-084 section 3): the fixed platform instruction (`instruction.ts`) posted as one ordinary
// prompt of the person who pressed it to the task the pull request is linked to – the chat's send code
// (`core/chat/actions.ts` `sendPrompt`: signed, sealed, kept for a retry after a lost answer). The task's row is loaded
// first when the browser does not hold it. Every follow-up continues the task's own conversation (ADR-072), so the AI
// that wrote the pull request resolves its conflicts with its full context. After the send the person's request is
// recorded as the task's `asked` involvement (ADR-650, `involvement.recordAsk`). The instruction went out already, so a
// refusal of that record never fails the send: it is named to the person, who can try the record again (slice
// `followups`, ADR-4749).
import { sendPrompt } from '../chat/actions';
import { uuid7 } from '../encoding/ids';
import { attempt } from '../store/slices/followups';
import type { TasksContext } from '../tasks/pull';
import { loadTask } from '../tasks/send';
import { type PullRef, pullLabel } from './address';
import { fixConflictsInstruction } from './instruction';
import { recordAsk } from './involvement';
import { linkErrorCode } from './links';

/** Sends the instruction for `ref` to `task` of `place`; returns the session the hub routed it to. */
export async function fixConflicts(
  context: TasksContext,
  task: string,
  ref: PullRef,
  place: { readonly org: string; readonly wg: string },
): Promise<string> {
  const row = context.store.getState().tasks.tasks[task] ?? (await loadTask(context, task));
  const session = await sendPrompt(context, row, fixConflictsInstruction(ref));
  const id = uuid7();
  await attempt(
    context.store,
    { id: `ask ${task} ${pullLabel(ref)}`, kind: 'ask', about: pullLabel(ref) },
    () => recordAsk(context, place.org, place.wg, task, ref, id),
    linkErrorCode,
  );
  return session;
}
