// Input of the chat (06-web.md section 5.2), only for users with `task:write`: a follow-up prompt (`Ctrl/⌘+Enter` or
// the button; it stays enabled while the main session works – the session queues the prompt), **Stop** (`interrupt`)
// and in the session menu **End session** (`stop`) while the hub offers them (`session_row.controls`: interrupt while
// the session is `working`, stop until it begins to end). A failed
// send keeps the sealed prompt for an identical retry (`core/chat/actions.ts`). Offline, the button says so. Files and
// images go with the prompt (ADR-109, `composer/Attachments.tsx`): button, drop or paste; uploaded before it is sealed.
// `useComposer` holds text, sending, controls and the failure; the input of the task tab "Claude Code"
// (`task-tabs/terminal/ClaudeInput.tsx`, KONZEPT E-43) uses it as well, so both send the same signed prompt.
import { type KeyboardEvent, useId, useRef, useState } from 'react';
import { controlSession, type ControlAction, sendPrompt } from '../../../core/chat/actions';
import type { SessionEntry, TaskRow } from '../../../core/store/slices/tasks';
import { sendable, sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAboveKeyboard } from '../../responsive/keyboard';
import { useAppEnv } from '../../shell/context';
import {
  AttachButton,
  attachHandlers,
  AttachmentList,
  type Attachments,
  useAttachments,
} from '../../composer/Attachments';

export interface Composer {
  readonly text: string;
  readonly setText: (text: string) => void;
  readonly online: boolean;
  /** A prompt is being sent (its files uploaded first). */
  readonly sending: boolean;
  /** The files and images that go with the next prompt, and the drop and paste handlers that add to them. */
  readonly attachments: Attachments;
  readonly handlers: ReturnType<typeof attachHandlers>;
  /** Sending is not possible now (sending, offline or nothing to send). */
  readonly disabled: boolean;
  readonly failure: { readonly key: string; readonly code: string } | null;
  /** The main session works (Stop / Esc interrupt it). */
  readonly working: boolean;
  /** The main session is alive (End session stops it). */
  readonly alive: boolean;
  readonly send: () => Promise<void>;
  readonly control: (action: ControlAction) => Promise<void>;
}

/** The state and actions of a prompt input of `task` (its main session `main`). */
export function useComposer(task: TaskRow, main: SessionEntry | null): Composer {
  const { app } = useAppEnv();
  const online = useStore((state) => state.connection.online, app.store);
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [failure, setFailure] = useState<Composer['failure']>(null);
  const disabled = sending || !online || !sendable(text);
  const attachments = useAttachments();
  const handlers = attachHandlers(attachments, sending);

  const send = async () => {
    if (disabled) return;
    setSending(true);
    setFailure(null);
    try {
      // the files first: the prompt names only objects the hub holds complete (ADR-109)
      const refs = await attachments.upload(app.tasks, task.org_id, task.wg_id);
      await sendPrompt(app.tasks, task, text, refs);
      attachments.clear();
      setText('');
    } catch (thrown) {
      setFailure({ key: 'task.chat.send.failed', code: sendErrorCode(thrown) });
    }
    setSending(false);
  };

  const control = async (action: ControlAction) => {
    setFailure(null);
    try {
      await controlSession(app.tasks, main!.row.session_id, action);
    } catch (thrown) {
      setFailure({ key: 'task.chat.control.failed', code: sendErrorCode(thrown) });
    }
  };

  return {
    text,
    setText,
    online,
    sending,
    attachments,
    handlers,
    disabled,
    failure,
    // the controls the hub offers for the main session (contracts/changes/TASK-SESSION-FACTS.md)
    working: main?.row.controls?.includes('interrupt') === true,
    alive: main?.row.controls?.includes('stop') === true,
    send,
    control,
  };
}

export function ChatComposer({ task, main }: { readonly task: TaskRow; readonly main: SessionEntry | null }) {
  const { t, error } = useI18n();
  const composer = useComposer(task, main);
  const { text, setText, online, sending, attachments, handlers, disabled, failure, working, alive, send, control } =
    composer;
  const label = useId();

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void send();
    }
  };

  // stays above the on-screen keyboard while typing (06-web.md section 12.1)
  const form = useRef<HTMLFormElement>(null);
  useAboveKeyboard(form);
  return (
    <form
      ref={form}
      className="flex flex-col gap-2 border-t border-gray-200 pt-3"
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
      onDrop={handlers.onDrop}
      onDragOver={handlers.onDragOver}
      data-testid="chat.composer"
    >
      <label htmlFor={label} className="sr-only">
        {t('task.chat.prompt.label')}
      </label>
      <textarea
        id={label}
        className="min-h-20 w-full rounded border border-gray-300 p-2"
        placeholder={t('task.chat.prompt.placeholder')}
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        onPaste={handlers.onPaste}
        data-testid="chat.composer.prompt"
      />
      <AttachmentList attachments={attachments} disabled={sending} testId="chat.composer.attachments" />
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="submit"
          className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
          disabled={disabled}
          data-testid="chat.composer.send"
        >
          {online ? t('task.chat.send') : t('task.chat.offline')}
        </button>
        <AttachButton attachments={attachments} disabled={sending} testId="chat.composer.attach" />
        {working && (
          <button
            type="button"
            className="min-h-11 rounded border border-red-700 px-4 text-red-800"
            onClick={() => void control('interrupt')}
            data-testid="chat.control.stop"
          >
            {t('task.chat.stop')}
          </button>
        )}
        {alive && (
          <details className="relative" data-testid="chat.control.menu">
            <summary className="flex min-h-11 cursor-pointer items-center rounded border border-gray-300 px-3">
              {t('task.chat.more')}
            </summary>
            <div className="absolute bottom-12 left-0 z-10 rounded border border-gray-200 bg-white p-1 shadow">
              <button
                type="button"
                className="min-h-11 whitespace-nowrap px-3 text-left text-red-800"
                onClick={() => void control('stop')}
                data-testid="chat.control.end"
              >
                {t('task.chat.end')}
              </button>
            </div>
          </details>
        )}
        <span className="hidden text-xs text-gray-600 md:inline">{t('task.chat.send.shortcut')}</span>
      </div>
      {failure !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="chat.composer.error" data-code={failure.code}>
          {t(failure.key, { reason: error(failure.code).title })}
        </p>
      )}
    </form>
  );
}
