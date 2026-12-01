// The text input of a live local session for its starter (KONZEPT E-46 and E-47, ADR-308): the browser shows only the
// text protocol, and the starter's input is text. The same input as for prompts (`ClaudeInput`) drives it: Enter sends
// the line plus a carriage return as `session.input` events (`sendInput`, in pieces of at most `INPUT_MAX`
// characters, in order), and the runner of the starter's Mac types it into the tmux session; Esc interrupts the turn
// with the `interrupt` control as for every session. A refused line stays in the field and is reported once.
import { useState } from 'react';
import { inputPieces, sendInput } from '../../../core/sessions/input';
import { sendErrorCode } from '../../../core/tasks/send';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useAppEnv } from '../../shell/context';
import type { Composer } from '../chat/ChatComposer';

/** The composer of the local session `session` of `task`: `prompts` with its sending replaced by typed text. */
export function useLocalInput(task: TaskRow, session: string, prompts: Composer): Composer {
  const { app } = useAppEnv();
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [failure, setFailure] = useState<Composer['failure']>(null);
  const send = async () => {
    if (sending) return;
    setSending(true);
    setFailure(null);
    try {
      for (const piece of inputPieces(`${text}\r`)) await sendInput(app.tasks, task, session, piece);
      setText('');
    } catch (thrown) {
      setFailure({ key: 'task.terminal.local-session.failed', code: sendErrorCode(thrown) });
    }
    setSending(false);
  };
  return {
    ...prompts,
    text,
    setText,
    sending,
    disabled: sending || !prompts.online,
    failure: failure ?? prompts.failure,
    // Esc interrupts the local session's turn whenever its starter presses it
    working: true,
    send,
  };
}
