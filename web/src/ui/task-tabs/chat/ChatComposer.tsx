// Input of the chat (06-web.md section 5.2), only for users with `task:write`: a follow-up prompt (`Ctrl/⌘+Enter` or
// the button; it stays enabled while the main session works – the session queues the prompt), **Stop** (`interrupt`)
// and in the session menu **End session** (`stop`) while the hub offers them (`session_row.controls`: interrupt while
// the session is `working`, stop until it begins to end). A failed
// send keeps the sealed prompt for an identical retry (`core/chat/actions.ts`). Offline, the button says so. Files and
// images go with the prompt (ADR-109, `composer/Attachments.tsx`): button, drop or paste; uploaded before it is sealed.
// `useComposer` holds text, sending, controls and the failure; the input of the task tab "Claude Code"
// (`task-tabs/terminal/ClaudeInput.tsx`, KONZEPT E-43) uses it as well, so both send the same signed prompt.
import { type KeyboardEvent, useId, useRef, useState } from 'react';
import { controlSession, type ControlAction, sendPromptEvent } from '../../../core/chat/actions';
import type { SessionEntry, TaskRow } from '../../../core/store/slices/tasks';
import { isReviewRunning, sendable, sendErrorCode } from '../../../core/tasks/send';
import { formatNumber } from '../../../core/i18n';
import { workManagementOn } from '../../../core/work/features';
import { MENTION_MAX, mentionedIn, postMentions } from '../../../core/work/watchers';
import { useFocusAfter } from '../../a11y/focusAfter';
import {
  type FailedMention,
  heldLatest,
  MentionNotice,
  type MentionOutcome,
  MentionPicker,
  noticesAfter,
  noticesBefore,
  useMentionNotices,
} from './Mentions';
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
  /** Sending is not possible now (sending, offline, nothing to send, or more people named than the hub takes). */
  readonly disabled: boolean;
  /** How many people the prompt names while that is more than `MENTION_MAX`, the hub's bound; null otherwise. */
  readonly tooMany: number | null;
  readonly failure: { readonly key: string; readonly code: string } | null;
  /** The main session works (Stop / Esc interrupt it). */
  readonly working: boolean;
  /** The main session is alive (End session stops it). */
  readonly alive: boolean;
  readonly send: () => Promise<void>;
  readonly control: (action: ControlAction) => Promise<void>;
  /** The hub has work management on: the composer offers the mention picker (WM-17). */
  readonly work: boolean;
  /** What the hub answered the mentions of the last prompt, null for none. */
  readonly mentions: MentionOutcome | null;
  /** The failures of earlier prompts with their "Try again" (then their answers), oldest prompt first, at most
   *  `EARLIER` (`Mentions.tsx`); empty for none. */
  readonly earlier: readonly MentionOutcome[];
  /** The failures older than `earlier`, folded into one line, oldest prompt first; never dropped. */
  readonly folded: readonly FailedMention[];
  /** Names the people of a failed mention to the hub again (the same prompt event); settles with the hub's answer. */
  readonly tellAgain: (failed: FailedMention) => Promise<void>;
  /** "Try again" of the fold: every folded prompt's people again, each prompt its own request (only while none of
   *  them waits for the hub). */
  readonly tellFolded: () => void;
}

/** The state and actions of a prompt input of `task` (its main session `main`). */
export function useComposer(task: TaskRow, main: SessionEntry | null): Composer {
  const { app } = useAppEnv();
  const online = useStore((state) => state.connection.online, app.store);
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const [failure, setFailure] = useState<Composer['failure']>(null);
  const attachments = useAttachments();
  const handlers = attachHandlers(attachments, sending);

  // the people a prompt mentions, told through the hub once it stored the prompt (ADR-906 section 9; WM-17): only while
  // the hub has work management on - off, a prompt is sent exactly as before and nothing more is sent
  const work = useStore(workManagementOn, app.store);
  // the notice of the last prompt that named people, and the failures of earlier prompts, each with its "Try again"
  // (then its answer) - one state, so a prompt and an answer never read each other's stale half, kept for the task
  // beyond this composer, with the prompt event the last notice belongs to (`held.latest`: an answer for an earlier
  // prompt never replaces the later notice) and the order of the prompts that named people (`held.order`)
  const { notices, update: setNotices, held } = useMentionNotices(app.store, task.task_id);
  // a prompt that names more people than the hub's route takes is not sent: said with the count, never cut
  const named = work ? mentionedIn(text).length : 0;
  const tooMany = named > MENTION_MAX ? named : null;
  const disabled = sending || !online || !sendable(text) || tooMany !== null;
  /** Names `users` of the prompt `eventId` to the hub; `failed` is the code of the failure "Try again" answers, whose
   *  notice keeps its place (and the focus on its button) while the hub has not answered. */
  const tell = async (eventId: string, users: readonly string[], failed: string | null) => {
    const shown = (outcome: MentionOutcome) => {
      const last = held.latest === eventId;
      setNotices((was) => noticesAfter(was, outcome, last, held.order));
    };
    shown(
      failed === null
        ? { status: 'naming', eventId, users }
        : { status: 'failed', eventId, users, code: failed, again: true },
    );
    try {
      const answer = await postMentions(app.tasks, task.task_id, eventId, users);
      shown({ status: 'answered', eventId, users, ...answer });
    } catch (thrown) {
      shown({ status: 'failed', eventId, users, code: sendErrorCode(thrown), again: false });
    }
  };

  const send = async () => {
    if (disabled) return;
    setSending(true);
    setFailure(null);
    // the notice of the mentions belongs to the last prompt that mentioned someone: a prompt that names nobody keeps it
    // (and its "Try again"); one that names people replaces it, and every failure still standing - the last prompt's
    // own and those kept before, one by one or folded - stays beside it with its "Try again" (`noticesBefore`)
    const users = work ? mentionedIn(text) : [];
    if (users.length > 0) {
      heldLatest(held, null);
      setNotices((was) => noticesBefore(was, held.order));
    }
    try {
      // the files first: the prompt names only objects the hub holds complete (ADR-109)
      const refs = await attachments.upload(app.tasks, task.org_id, task.wg_id);
      const sent = await sendPromptEvent(app.tasks, task, text, refs);
      attachments.clear();
      setText('');
      if (users.length > 0) {
        heldLatest(held, sent.eventId);
        void tell(sent.eventId, users, null);
      }
    } catch (thrown) {
      const key = isReviewRunning(thrown) ? 'task.review_running' : 'task.chat.send.failed';
      setFailure({ key, code: sendErrorCode(thrown) });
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
    tooMany,
    failure,
    // the controls the hub offers for the main session (contracts/changes/TASK-SESSION-FACTS.md)
    working: main?.row.controls?.includes('interrupt') === true,
    alive: main?.row.controls?.includes('stop') === true,
    send,
    control,
    work,
    mentions: notices.mentions,
    earlier: notices.earlier,
    folded: notices.folded,
    tellAgain: (failed: FailedMention) => tell(failed.eventId, failed.users, failed.code),
    // the fold's button offers it only while none of its calls waits for the hub
    tellFolded: () => {
      for (const failed of notices.folded) void tell(failed.eventId, failed.users, failed.code);
    },
  };
}

export function ChatComposer({ task, main }: { readonly task: TaskRow; readonly main: SessionEntry | null }) {
  const { t, error } = useI18n();
  const composer = useComposer(task, main);
  const { text, setText, online, sending, attachments, handlers, disabled, failure, working, alive, send, control } =
    composer;
  const label = useId();
  const field = useRef<HTMLTextAreaElement>(null);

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
      className="flex flex-col gap-2"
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
      {/* the design's composer: one box with the field and a bar below it - the shortcut on the left, the actions on
          the right, "Send" the last, primary one */}
      <div className="flex min-w-0 flex-col rounded-xl border border-gray-200 bg-white" data-testid="chat.composer.box">
        <textarea
          ref={field}
          id={label}
          className="min-h-24 w-full resize-y rounded-t-xl border-0 bg-transparent p-4 text-sm text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
          placeholder={t('task.chat.prompt.placeholder')}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={onKeyDown}
          onPaste={handlers.onPaste}
          data-testid="chat.composer.prompt"
        />
        <AttachmentList attachments={attachments} disabled={sending} testId="chat.composer.attachments" />
        <div className="flex flex-wrap items-center gap-2 border-t border-gray-200 px-4 py-2">
          <span className="hidden text-xs text-gray-500 md:inline">{t('task.chat.send.shortcut')}</span>
          <span className="flex-1" aria-hidden="true" />
          {composer.work && (
            <MentionPicker task={task} text={text} setText={setText} field={field} disabled={sending} />
          )}
          <AttachButton attachments={attachments} disabled={sending} testId="chat.composer.attach" />
          {alive && (
            <details className="relative" data-testid="chat.control.menu">
              <summary className="flex min-h-11 cursor-pointer items-center rounded-lg border border-gray-300 px-4 text-sm font-medium md:min-h-8">
                {t('task.chat.more')}
              </summary>
              <div className="absolute bottom-12 right-0 z-10 rounded-lg border border-gray-200 bg-white p-1">
                <button
                  type="button"
                  className="min-h-11 whitespace-nowrap px-4 text-left text-red-800"
                  onClick={() => void control('stop')}
                  data-testid="chat.control.end"
                >
                  {t('task.chat.end')}
                </button>
              </div>
            </details>
          )}
          {working && (
            <button
              type="button"
              className="inline-flex min-h-11 items-center rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 hover:bg-gray-50 md:min-h-8"
              onClick={() => void control('interrupt')}
              data-testid="chat.control.stop"
            >
              {t('task.chat.stop')}
            </button>
          )}
          <button
            type="submit"
            className="inline-flex min-h-11 items-center rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-50 md:min-h-8"
            disabled={disabled}
            data-testid="chat.composer.send"
          >
            {online ? t('task.chat.send') : t('task.chat.offline')}
          </button>
        </div>
      </div>
      {failure !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="chat.composer.error" data-code={failure.code}>
          {t(failure.key, { reason: error(failure.code).title })}
        </p>
      )}
      <ComposerMentions task={task} composer={composer} prompt={() => field.current} />
    </form>
  );
}

/**
 * The notice of the mentions of the last prompt of a prompt input (`MentionNotice`): whom the hub mentioned and skipped,
 * or the failure with "Try again". Both inputs show it - the chat's and the terminal tab's (`ClaudeInput`) - since both
 * send through `useComposer`. The failures of earlier prompts stand above the last prompt's notice in the order of
 * their prompts, each with its own "Try again" (`useComposer`'s `earlier`, the rule in `Mentions.tsx`); each keeps its
 * place by its prompt event. Older failures stand above them in one folded line with one "Try again" for all of them
 * (`useComposer`'s `folded`). A notice's button goes once the hub answered: the prompt (`prompt`) takes the focus,
 * never the body; after another failure the button stays and keeps it - the fold's as well.
 */
export function ComposerMentions({
  task,
  composer,
  prompt,
}: {
  readonly task: TaskRow;
  readonly composer: Composer;
  readonly prompt: () => HTMLElement | null;
}) {
  const { t, locale } = useI18n();
  // here, not in the fold's line: the line goes once every folded prompt is answered, the focus must still be moved
  const focusAfter = useFocusAfter();
  const fold = useRef<HTMLDivElement>(null);
  // while the switch is off nothing of the mentions renders and so nothing of them is sent (ADR-906 section 10, "The
  // switch"); the notices kept for the task stay hidden and stand again, with their "Try again", once it is on
  if (!composer.work) return null;
  const quiet = composer.mentions === null && composer.earlier.length === 0 && composer.folded.length === 0;
  if (quiet && composer.tooMany === null) return null;
  const folded = composer.folded.length;
  const waiting = composer.folded.some((failed) => failed.again);
  return (
    <>
      {composer.tooMany !== null && (
        <p className="text-sm text-theme-text-muted" role="status" data-testid="chat.mention.too-many">
          {t('watching.mention.too-many', {
            max: formatNumber(MENTION_MAX, locale),
            count: formatNumber(composer.tooMany, locale),
          })}
        </p>
      )}
      {folded > 0 && (
        <div ref={fold} data-testid="chat.mention.folded" data-events={composer.folded.map((f) => f.eventId).join(' ')}>
          <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" role="alert">
            <span data-testid="chat.mention.folded.text">
              {t(folded === 1 ? 'watching.mention.folded.one' : 'watching.mention.folded.other', {
                count: formatNumber(folded, locale),
              })}
            </span>
            <button
              type="button"
              className="min-h-11 rounded border border-theme-border px-2 text-theme-text md:min-h-8"
              aria-disabled={waiting || undefined}
              onClick={() => {
                if (waiting) return;
                focusAfter(() => {
                  const button =
                    fold.current?.querySelector<HTMLElement>('[data-testid="chat.mention.folded.retry"]') ?? null;
                  if (button === null) return prompt();
                  return button.getAttribute('aria-disabled') === 'true' ? null : button;
                });
                composer.tellFolded();
              }}
              data-testid="chat.mention.folded.retry"
            >
              {t('watching.mention.retry')}
            </button>
          </p>
        </div>
      )}
      {composer.earlier.map((outcome) => (
        <OneNotice
          key={outcome.eventId}
          task={task}
          composer={composer}
          outcome={outcome}
          prompt={prompt}
          testId="chat.mention.notice.earlier"
        />
      ))}
      {composer.mentions !== null && (
        <OneNotice
          task={task}
          composer={composer}
          outcome={composer.mentions}
          prompt={prompt}
          testId="chat.mention.notice"
        />
      )}
    </>
  );
}

/** One notice of `ComposerMentions`, its "Try again" keeping the focus in its own box. */
function OneNotice({
  task,
  composer,
  outcome,
  prompt,
  testId,
}: {
  readonly task: TaskRow;
  readonly composer: Composer;
  readonly outcome: MentionOutcome;
  readonly prompt: () => HTMLElement | null;
  readonly testId: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const focusAfter = useFocusAfter();
  return (
    <div ref={box} data-testid={testId} data-event={outcome.eventId}>
      <MentionNotice
        task={task}
        outcome={outcome}
        retry={(failed) => {
          focusAfter(() => {
            const button = box.current?.querySelector<HTMLElement>('[data-testid="chat.mention.retry"]') ?? null;
            if (button === null) return prompt();
            return button.getAttribute('aria-disabled') === 'true' ? null : button;
          });
          void composer.tellAgain(failed);
        }}
      />
    </div>
  );
}
