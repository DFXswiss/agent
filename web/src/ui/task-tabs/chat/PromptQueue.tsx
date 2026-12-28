// The queue of a task above the composer (06-web.md section 5.2, ADR-083 section 3), for every reader: "N instructions
// waiting" (nothing while none waits), the first ten waiting prompts in delivery order with their sender (the verified
// author, "you" for oneself, "(through their agent)" when the hub received the prompt from the author's agent) and
// their state - waiting, waiting for the device (the session's device is offline or there is none), being withdrawn -
// and, for a prompt that has waited past the hub's fixed period, that it has not reached the AI and why. A writer
// withdraws their own prompts that are not already being withdrawn ("Withdraw"); a refusal is shown with its reason
// (`peer_outdated`: the device must be updated first). The queue is read when the chat opens and again after changes of
// the task, its sessions and its prompts (`core/chat/queue.ts`). A task may have thousands queued: only the first ten
// are asked for, the heading names the hub's number of all, and "Show all {n}" leads to the list page of the queue
// (`screens/task/QueueScreen.tsx`), which shows the same rows. After a withdrawal the hub's number is known again with
// the next read; until then, and with a hub that names none, both say no number.
//
// The tab "Claude Code" (`look="claude"`, ADR-105 addendum of 2026-12-02) draws each waiting prompt as Claude Code
// draws a queued message: `❯ text` dimmed on the prompt bar and below it `⎿  Queued · <sender> · <state>` with
// "Withdraw" as a text button, and the hub's mark of a prompt that has not reached the AI for its fixed period as a
// line below in Claude Code's warning colour; no heading (its count is the section's label) and no frame.
import '../../../core/i18n/lazy/queue';
import { createContext, memo, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { QUEUE_FIRST, type QueueWatch, watchQueue, withdrawPrompt } from '../../../core/chat/queue';
import { formatNumber } from '../../../core/i18n';
import { requestErrorCode } from '../../../core/requests/client';
import type { QueuedPrompt } from '../../../core/store/slices/queue';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowAttributes } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { usePeople } from '../people';
import { Branch, LINE_BUTTON, PromptBar } from '../terminal/look';
import { CLAUDE } from '../terminal/theme';
import { MentionText } from './MentionText';
import type { Look } from './Timeline';
import '../../../core/i18n/lazy/calm';
import '../../../core/i18n/lazy/claude';

interface Failure {
  readonly event: string;
  readonly code: string;
}

/** Who sent a waiting prompt, in words ("You", "<name> (through their agent)"). */
export function useSender(org: string): (prompt: QueuedPrompt) => string {
  const { t } = useI18n();
  const { me, name } = usePeople(org);
  return (prompt) => {
    if (prompt.authorId === me) return t(prompt.viaAgent ? 'queue.you.via-agent' : 'queue.you');
    return prompt.viaAgent ? t('queue.via-agent', { name: name(prompt.authorId) }) : name(prompt.authorId);
  };
}

function Sender({ org, prompt }: { readonly org: string; readonly prompt: QueuedPrompt }) {
  const said = useSender(org);
  return <span data-testid="chat.queue.author">{said(prompt)}</span>;
}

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

export const QueueContext = createContext<QueueActions | null>(null);

export const promptKey = (prompt: QueuedPrompt): string => prompt.eventId;

export const promptAttributes = (prompt: QueuedPrompt): RowAttributes => ({
  className: 'flex flex-wrap items-center gap-x-2',
  'data-testid': 'chat.queue.item',
  'data-event': prompt.eventId,
  'data-state': prompt.state,
  'data-author': prompt.authorId,
});

export function QueueRow({ item: prompt }: { readonly item: QueuedPrompt }) {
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

/** "Withdraw" of the waiting prompts of `task`: the one being withdrawn, the last refusal and what the rows need. */
export function useQueueActions(
  task: TaskRow,
  writer: boolean,
  texts: ReadonlyMap<string, string> = NO_TEXTS,
  onDone?: () => void,
): QueueActions {
  const { app } = useAppEnv();
  const me = useStore((state) => state.me.userId, app.store);
  const [busy, setBusy] = useState<string | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  return useMemo<QueueActions>(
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
          .then(() => onDone?.())
          .catch((caught: unknown) => setFailure({ event, code: requestErrorCode(caught) }))
          .finally(() => setBusy(null));
      },
      texts,
    }),
    [app, task.org_id, task.task_id, writer, me, busy, failure, texts, onDone],
  );
}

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
  const watch = useRef<QueueWatch | null>(null);
  useEffect(() => {
    const started = watchQueue(app.tasks, task.task_id);
    watch.current = started;
    return started.stop;
  }, [app, task.task_id]);
  useEffect(() => watch.current!.prompts(prompts), [prompts]);
  const actions = useQueueActions(task, writer, texts);
  if (queue === null) return null;
  const { total, next, prompts: waiting } = queue;
  // a number of the hub stands also without a row that can be read; only without one do the rows and the cursor decide
  if (total === 0 || (total === null && waiting.length === 0 && next === null)) return null;
  const shown = waiting.slice(0, QUEUE_FIRST);
  // more wait than stand here: by the hub's number, or without one further ones behind its cursor (also after a
  // withdrawal whose new read failed) or the rest of a queue it answered whole
  const more = total === null ? next !== null || waiting.length > shown.length : total > shown.length;
  // the hub's number, or none: the rows here are not counted in its place
  const heading =
    total === null
      ? t('queue.heading.uncounted')
      : t(`queue.heading.${new Intl.PluralRules(locale).select(total)}`, { count: formatNumber(total, locale) });
  const claude = look === 'claude';
  const Row = claude ? ClaudeQueueRow : QueueRow;
  return (
    <section
      // the chat: quiet lines in the timeline's inset, no box of their own (the prototype's `tp-quiet`)
      className={claude ? 'flex flex-col' : 'flex flex-col gap-1 py-2 pl-8 text-xs text-gray-500'}
      {...(claude ? { 'aria-label': heading } : { 'aria-labelledby': 'chat-queue-heading' })}
      data-testid="chat.queue"
      {...(total !== null && { 'data-count': total })}
    >
      {!claude && (
        <h3 id="chat-queue-heading" className="text-xs font-normal text-gray-500" data-testid="chat.queue.heading">
          {heading}
        </h3>
      )}
      <QueueContext.Provider value={actions}>
        <ul
          className={claude ? 'flex flex-col' : 'flex flex-col gap-1'}
          data-calm-list=""
          data-testid="chat.queue.list"
        >
          {shown.map((prompt) => (
            <li key={promptKey(prompt)} data-calm-item="" {...(claude ? claudeAttributes : promptAttributes)(prompt)}>
              <Row item={prompt} />
            </li>
          ))}
        </ul>
      </QueueContext.Provider>
      {more && (
        <Link
          className={
            claude
              ? LINE_BUTTON
              : 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline md:min-h-8'
          }
          {...(claude && { style: { color: CLAUDE.permission } })}
          to={`/o/${encodeURIComponent(task.org_id)}/t/${encodeURIComponent(task.task_id)}/queue`}
          data-testid="chat.queue.show-all"
          {...(total !== null && { 'data-total': total })}
        >
          {total === null
            ? t('calm.overview.show-all.more')
            : t('calm.overview.show-all', { count: formatNumber(total, locale) })}
        </Link>
      )}
    </section>
  );
});
