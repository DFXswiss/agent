// The queue of a task above the composer (06-web.md section 5.2, ADR-083 section 3), for every reader: "N
// instructions waiting" (nothing while none waits), the waiting prompts in delivery order with their sender (the
// verified author, "you" for oneself, "(through their agent)" when the hub received the prompt from the author's
// agent) and their state - waiting, waiting for the device (the session's device is offline or there is none), being
// withdrawn - and, for a prompt that has waited past the hub's fixed period, that it has not reached the AI and why. A
// writer withdraws their own prompts that are not already being withdrawn ("Withdraw"); a refusal is
// shown with its reason (`peer_outdated`: the device must be updated first). The queue is read when the chat opens
// and again after changes of the task, its sessions and its prompts (`core/chat/queue.ts`). The waiting prompts are a
// windowed list (`task.queue`, KOR-35, ADR-086 section 1): a task may have thousands queued.
//
// The tab "Claude Code" (`look="claude"`, ADR-105 addendum of 2026-12-02) draws each waiting prompt as Claude Code
// draws a queued message: `❯ text` dimmed on the prompt bar and below it `⎿  Queued · <sender> · <state>` with
// "Withdraw" as a text button, and the hub's mark of a prompt that has not reached the AI for its fixed period as a
// line below in Claude Code's warning colour; no heading (its count is the section's label) and no frame.
import '../../../core/i18n/lazy/queue';
import { createContext, memo, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { type QueueWatch, watchQueue, withdrawPrompt } from '../../../core/chat/queue';
import { requestErrorCode } from '../../../core/requests/client';
import type { QueuedPrompt } from '../../../core/store/slices/queue';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowAttributes, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { usePeople } from '../people';
import { Branch, LINE_BUTTON, PromptBar } from '../terminal/look';
import { CLAUDE } from '../terminal/theme';
import { MentionText } from './MentionText';
import type { Look } from './Timeline';
import '../../../core/i18n/lazy/claude';

interface Failure {
  readonly event: string;
  readonly code: string;
}

function Sender({ org, prompt }: { readonly org: string; readonly prompt: QueuedPrompt }) {
  const { t } = useI18n();
  const { me, name } = usePeople(org);
  let text: string;
  if (prompt.authorId === me) text = t(prompt.viaAgent ? 'queue.you.via-agent' : 'queue.you');
  else text = prompt.viaAgent ? t('queue.via-agent', { name: name(prompt.authorId) }) : name(prompt.authorId);
  return <span data-testid="chat.queue.author">{text}</span>;
}

/** Rows of the queue rendered at first and per move, and the cap. */
export const QUEUE_PAGE = 20;
export const QUEUE_MAX = 100;

interface QueueActions {
  readonly org: string;
  readonly writer: boolean;
  readonly me: string | null;
  readonly busy: string | null;
  readonly failure: Failure | null;
  readonly withdraw: (event: string) => void;
  /** The texts of the waiting prompts by event (Claude Code's look). */
  readonly texts: ReadonlyMap<string, string>;
}

const QueueContext = createContext<QueueActions | null>(null);

const promptKey = (prompt: QueuedPrompt): string => prompt.eventId;

const promptAttributes = (prompt: QueuedPrompt): RowAttributes => ({
  className: 'flex flex-wrap items-center gap-x-2',
  'data-testid': 'chat.queue.item',
  'data-event': prompt.eventId,
  'data-state': prompt.state,
  'data-author': prompt.authorId,
});

function QueueRow({ item: prompt }: { readonly item: QueuedPrompt }) {
  const { t, error } = useI18n();
  const { org, writer, me, busy, failure, withdraw } = useContext(QueueContext)!;
  return (
    <>
      <Sender org={org} prompt={prompt} />
      {/* the state as a quiet word of the line, no chip (the DFX Work design) */}
      <span aria-hidden="true">·</span>
      <span data-testid="chat.queue.state">{t(`queue.state.${prompt.state}`)}</span>
      {prompt.undelivered !== null && (
        <p
          className="basis-full text-amber-900"
          role="status"
          data-testid="chat.queue.undelivered"
          data-reason={prompt.undelivered.reason}
        >
          {t(`queue.undelivered.${prompt.undelivered.reason}`)}
        </p>
      )}
      {writer && prompt.authorId === me && prompt.state !== 'withdrawing' && (
        <button
          type="button"
          className="inline-flex min-h-11 items-center rounded-lg px-2 font-medium text-gray-700 hover:bg-gray-100 hover:text-gray-900 disabled:opacity-50 md:min-h-8"
          disabled={busy !== null}
          onClick={() => withdraw(prompt.eventId)}
          data-testid="chat.queue.withdraw"
        >
          {t(busy === prompt.eventId ? 'queue.withdrawing' : 'queue.withdraw')}
        </button>
      )}
      {failure?.event === prompt.eventId && (
        <p className="basis-full text-red-800" role="alert" data-testid="chat.queue.error" data-code={failure.code}>
          {failure.code === 'peer_outdated'
            ? t('queue.error.peer_outdated')
            : t('queue.error', { reason: error(failure.code).title })}
        </p>
      )}
    </>
  );
}

/** A waiting prompt as Claude Code draws a queued message (module comment). */
function ClaudeQueueRow({ item: prompt }: { readonly item: QueuedPrompt }) {
  const { t, error } = useI18n();
  const { org, writer, me, busy, failure, withdraw, texts } = useContext(QueueContext)!;
  return (
    <>
      <PromptBar dim testId="chat.queue.text">
        {/* a mention reads as `@<name>` as in the chat (WM-17); with the switch off the plain text as before */}
        <MentionText text={texts.get(prompt.eventId) ?? ''} off="plain" />
      </PromptBar>
      <Branch color={CLAUDE.inactive}>
        {`${t('claude.queued')} · `}
        <Sender org={org} prompt={prompt} />
        {' · '}
        <span data-testid="chat.queue.state">{t(`queue.state.${prompt.state}`)}</span>
        {writer && prompt.authorId === me && prompt.state !== 'withdrawing' && (
          <>
            {' · '}
            <button
              type="button"
              className={LINE_BUTTON}
              style={{ color: CLAUDE.permission }}
              disabled={busy !== null}
              onClick={() => withdraw(prompt.eventId)}
              data-testid="chat.queue.withdraw"
            >
              {t(busy === prompt.eventId ? 'queue.withdrawing' : 'queue.withdraw')}
            </button>
          </>
        )}
      </Branch>
      {prompt.undelivered !== null && (
        <Branch first={false} color={CLAUDE.warning} role="status" testId="chat.queue.undelivered">
          <span data-reason={prompt.undelivered.reason}>{t(`queue.undelivered.${prompt.undelivered.reason}`)}</span>
        </Branch>
      )}
      {failure?.event === prompt.eventId && (
        <Branch first={false} color={CLAUDE.error} role="alert" testId="chat.queue.error">
          <span data-code={failure.code}>
            {failure.code === 'peer_outdated'
              ? t('queue.error.peer_outdated')
              : t('queue.error', { reason: error(failure.code).title })}
          </span>
        </Branch>
      )}
    </>
  );
}

const claudeAttributes = (prompt: QueuedPrompt): RowAttributes => ({
  ...promptAttributes(prompt),
  className: '',
});

interface PromptQueueProps {
  readonly task: TaskRow;
  readonly writer: boolean;
  /** The number of prompts in the chat's timeline (another number reads the queue again). */
  readonly prompts: number;
  /** The chat's panel or Claude Code's queued messages (the tab "Claude Code"). */
  readonly look?: Look;
  /** The texts of the prompts by event (Claude Code's look shows them). */
  readonly texts?: ReadonlyMap<string, string>;
}

const NO_TEXTS: ReadonlyMap<string, string> = new Map();

export const PromptQueue = memo(function PromptQueue({
  task,
  writer,
  prompts,
  look = 'chat',
  texts = NO_TEXTS,
}: PromptQueueProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const queue = useStore((state) => state.queue.byTask[task.task_id] ?? null, app.store);
  const me = useStore((state) => state.me.userId, app.store);
  const [busy, setBusy] = useState<string | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const watch = useRef<QueueWatch | null>(null);
  useEffect(() => {
    const started = watchQueue(app.tasks, task.task_id);
    watch.current = started;
    return started.stop;
  }, [app, task.task_id]);
  useEffect(() => watch.current!.prompts(prompts), [prompts]);
  const actions = useMemo<QueueActions>(
    () => ({
      org: task.org_id,
      writer,
      me,
      busy,
      failure,
      withdraw: (event: string) => {
        setBusy(event);
        setFailure(null);
        withdrawPrompt(app.tasks, task.task_id, event)
          .catch((caught: unknown) => setFailure({ event, code: requestErrorCode(caught) }))
          .finally(() => setBusy(null));
      },
      texts,
    }),
    [app, task.org_id, task.task_id, writer, me, busy, failure, texts],
  );
  if (queue === null || queue.prompts.length === 0) return null;
  const count = queue.prompts.length;
  const heading = t(`queue.heading.${new Intl.PluralRules(locale).select(count)}`, { count });
  const claude = look === 'claude';
  return (
    <section
      // the chat: quiet lines in the timeline's inset, no box of their own (the prototype's `tp-quiet`)
      className={claude ? 'flex flex-col' : 'flex flex-col gap-1 py-2 pl-8 text-xs text-gray-500'}
      {...(claude ? { 'aria-label': heading } : { 'aria-labelledby': 'chat-queue-heading' })}
      data-testid="chat.queue"
      data-count={count}
    >
      {!claude && (
        <h3 id="chat-queue-heading" className="text-xs font-normal text-gray-500" data-testid="chat.queue.heading">
          {heading}
        </h3>
      )}
      <QueueContext.Provider value={actions}>
        <WindowedList
          listId="task.queue"
          items={queue.prompts}
          getKey={promptKey}
          Row={claude ? ClaudeQueueRow : QueueRow}
          newest="start"
          size={QUEUE_PAGE}
          page={QUEUE_PAGE}
          maxRows={QUEUE_MAX}
          className={claude ? 'flex flex-col' : 'flex flex-col gap-1'}
          rowAttributes={claude ? claudeAttributes : promptAttributes}
          rowHeight="sm"
          byHand
          testId="chat.queue.list"
        />
      </QueueContext.Provider>
    </section>
  );
});
