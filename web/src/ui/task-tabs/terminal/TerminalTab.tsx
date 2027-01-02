// Tab "Claude Code" of a task (06-web.md section 5.2a, KONZEPT E-43 and E-46, ADR-105 and its addendum of 2026-12-02):
// in the browser the task looks like Claude Code started locally; a task of the second agent program has the same tab
// under that program's name. What it shows is the task's text protocol (E-46: the
// platform stores and transmits text only, there is no terminal recording) – the timeline of the chat
// (`core/chat/timeline.ts`) – drawn the way Claude Code 2.1.330 draws a conversation (`look="claude"`, the renderers of
// `ui/claude-items/`): each session's header, `❯` prompts on the prompt bar, `●` answers, runs of tool calls folded into
// one dim line, file changes with their diff, `✻ Worked for …` after each turn; newest at the bottom, earlier pages on
// demand. It opens at the newest line and follows new lines while it is there; scrolled away it stays put and offers
// "Jump to the latest item" (`useFollowEnd`, pull request #1014 of 2026-12-12).
//
// Below the conversation, where Claude Code has them: the start of the main session until it works or after it
// failed (`TerminalStart`, with "Retry" for writers), the spinner line while it works, the model access notice, the
// waiting prompts as Claude Code's queued messages (a waiting prompt is drawn there and not in the conversation until it
// was delivered), the one input (`ClaudeInput`: prompts stay signed `prompt` events, Enter sends, Esc interrupts) and
// below it the status line – for writers the session's permission mode ("⏵⏵ don't ask on", the mode the platform
// starts Claude Code in, `agent_guest/driver.py`) and "esc to interrupt" while it works, for everyone "ctrl+o to
// expand"; in full screen "esc to exit full screen" instead of "esc to interrupt", since the first Esc there only leaves
// full screen (pull request #1014). Readers see the conversation and a quiet "You have read access".
//
// Ctrl+O switches to the detailed transcript and back, as in Claude Code: every tool call and every hook decision
// expanded, and above each item the right-aligned dim line of its time (with milliseconds) and who wrote it – the
// author of a prompt, the model of an answer. "ctrl+o to expand" in the status line switches it on a click as well (a
// touch screen has no Ctrl+O); the status line then says so and switches back on a click.
//
// An ended local session of KONZEPT E-47 (removed by ADR-484) shows its text protocol like every other.
import { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { duration, turnSince } from '../../../core/chat/claude';
import { loadChat } from '../../../core/chat/actions';
import { promptCount } from '../../../core/chat/queue';
import { selectTimeline, type TimelineItem } from '../../../core/chat/timeline';
import { isRecord } from '../../../core/registry';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { programOf } from '../../../core/tasks/combination';
import { settled } from '../../../core/tasks/countdown';
import { retryPrompt } from '../../../core/tasks/send';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useOrgView } from '../../screens/tasks/hooks';
import { useCombinationText } from '../../composer/AgentChoice';
import { useAppEnv } from '../../shell/context';
import { taskPages } from '../../task-pages';
import { ComposerMentions, useComposer } from '../chat/ChatComposer';
import { ModelAccessCard } from '../chat/ModelAccessCard';
import { PromptQueue } from '../chat/PromptQueue';
import { ExpiredNote } from '../chat/ExpiredNote';
import { Timeline } from '../chat/Timeline';
import { useChatPaging } from '../chat/useChatPaging';
import { ClaudeInput } from './ClaudeInput';
import { FullScreen, useFollowEnd } from './follow';
import { AgentContext, Branch, ClaudeLine, DetailedContext, LINE_BUTTON } from './look';
import { TerminalStart } from './TerminalStart';
import { ACCENT, CLAUDE, FONT_FAMILY, RULE_COLOR, THEME } from './theme';
import '../../../core/i18n/lazy/claude';

const PROMPTS: ReadonlySet<string> = new Set(['prompt', 'session.input']);

/** The spinner line while the main session works: "✻ Working… (12s)", the time since the running turn began in grey. */
function Spinner({ since }: { readonly since: number | null }) {
  const { t } = useI18n();
  const now = useNow(true);
  return (
    <ClaudeLine color={ACCENT} testId="claude.spinner">
      <span aria-hidden="true">{'✻ '}</span>
      {`${t('claude.working')} `}
      <span style={{ color: CLAUDE.inactive }}>
        {t('claude.working.elapsed', { duration: duration(since === null ? 0 : Math.max(0, now - since)) })}
      </span>
    </ClaudeLine>
  );
}

/** The line below the input (module comment). */
function StatusLine({
  detailed,
  onToggle,
  interrupt,
  mode,
}: {
  readonly detailed: boolean;
  readonly onToggle: () => void;
  readonly interrupt: boolean;
  readonly mode: boolean;
}) {
  const { t } = useI18n();
  // the first Esc in full screen leaves it (`ProtocolPage`); only in the frame does Esc interrupt
  const full = useContext(FullScreen);
  const esc = full ? 'full' : interrupt ? 'interrupt' : null;
  if (detailed)
    return (
      <div className="whitespace-pre-wrap pl-[2ch]" data-testid="claude.status" data-detailed="true">
        <button
          type="button"
          className={LINE_BUTTON}
          style={{ color: CLAUDE.inactive }}
          onClick={onToggle}
          data-testid="claude.status.detailed"
        >
          {t('claude.status.detailed')}
        </button>
      </div>
    );
  return (
    <div className="whitespace-pre-wrap pl-[2ch]" data-testid="claude.status" data-detailed="false">
      {mode && (
        <span style={{ color: CLAUDE.error }} data-testid="claude.status.mode">
          {t('claude.mode.dont-ask')}
        </span>
      )}
      {/* only a working main session can be interrupted, and a writer's main session always shows the mode before */}
      {esc === 'interrupt' && (
        <span style={{ color: CLAUDE.inactive }} data-testid="claude.status.interrupt">
          {` · ${t('claude.status.interrupt')}`}
        </span>
      )}
      {esc === 'full' && (
        <span style={{ color: CLAUDE.inactive }} data-testid="claude.status.full">
          {`${mode ? ' · ' : ''}${t('claude.status.full')}`}
        </span>
      )}
      <span style={{ color: CLAUDE.inactive }}>{mode || esc !== null ? ' · ' : ''}</span>
      <button
        type="button"
        className={LINE_BUTTON}
        style={{ color: CLAUDE.inactive }}
        onClick={onToggle}
        data-testid="claude.status.expand"
      >
        {t('claude.status.expand')}
      </button>
    </div>
  );
}

/** The texts of the prompts by event. */
function promptTexts(items: readonly TimelineItem[]): Map<string, string> {
  const texts = new Map<string, string>();
  for (const item of items)
    if (
      PROMPTS.has(item.kind) &&
      item.eventId !== undefined &&
      isRecord(item.body) &&
      typeof item.body.text === 'string'
    )
      texts.set(item.eventId, item.body.text);
  return texts;
}

function ClaudeCodeView({ task }: { readonly task: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const select = useMemo(() => selectTimeline(task.wg_id, task.task_id, undefined, true), [task.wg_id, task.task_id]);
  const items = useStore(select, app.store);
  const paging = useChatPaging(task.org_id, task.wg_id, task.task_id);
  const load = useStore((state) => state.chat.loads[task.task_id] ?? null, app.store);
  const main = useStore(
    (state) => (task.main_session_id === null ? null : (state.tasks.sessions[task.main_session_id] ?? null)),
    app.store,
  );
  const queue = useStore((state) => state.queue.byTask[task.task_id] ?? null, app.store);
  const { state, userId } = useOrgView(task.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, task.wg_id);
  const composer = useComposer(task, main);
  const input = useRef<HTMLDivElement>(null);
  const [detailed, setDetailed] = useState(false);
  const { box, content, away, toNewest } = useFollowEnd();
  // Ctrl+O switches the detailed transcript, as in Claude Code
  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => {
      // an autofill dispatches keydown without a key
      if (typeof event.key !== 'string' || event.key.toLowerCase() !== 'o') return;
      if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      setDetailed((shown) => !shown);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  // a waiting prompt is drawn as Claude Code's queued message, not in the conversation
  // (only the first ones are read: a prompt behind them waits as well, unless it was withdrawn)
  const waiting = useMemo(() => new Set(queue?.prompts.map((prompt) => prompt.eventId) ?? []), [queue]);
  const behind = queue?.next ?? null;
  const left = useMemo(() => new Set(queue?.withdrawals.map((item) => item.eventId) ?? []), [queue]);
  const shown = useMemo(
    () =>
      waiting.size === 0
        ? items
        : items.filter(
            (item) =>
              item.eventId === undefined ||
              !(
                waiting.has(item.eventId) ||
                (behind !== null && item.kind === 'prompt' && item.seq > behind && !left.has(item.eventId))
              ),
          ),
    [items, waiting, behind, left],
  );
  const texts = useMemo(() => promptTexts(items), [items]);
  // a withdrawn prompt starts no turn; the spinner counts from the start of the running turn
  const withdrawn = useMemo(
    () => new Set(queue?.withdrawals.filter((item) => item.state === 'withdrawn').map((item) => item.eventId) ?? []),
    [queue],
  );
  const since = useMemo(() => turnSince(shown, withdrawn), [shown, withdrawn]);
  // the start of the main session stays visible until it works or failed
  const failed = main === null ? task.state === 'failed' : main.row.state === 'failed';
  const starting = !settled(task, main) || failed;
  const working = composer.working;
  const code = programOf(task);
  const text = useCombinationText();
  const program = text.program(code);
  const view = (
    <DetailedContext.Provider value={detailed}>
      <section
        className="claude-protocol flex min-h-0 flex-1 flex-col overflow-hidden leading-5"
        style={{ background: THEME.background, color: THEME.foreground, fontFamily: FONT_FAMILY }}
        aria-label={t('task.terminal.label', { program })}
        data-testid="task.terminal"
        data-detailed={detailed}
      >
        <div className="relative flex min-h-0 flex-1 flex-col">
          <div
            ref={box}
            // the browser's own scroll anchoring is off: `useFollowEnd` and the list hold the lines
            className="min-h-0 flex-1 overflow-y-auto px-2 py-1 text-sm [overflow-anchor:none]"
            data-testid="task.terminal.protocol"
            data-follow={away ? 'away' : 'end'}
          >
            <div ref={content}>
              {load?.status === 'error' && (
                <div role="alert" style={{ color: THEME.brightRed }} data-testid="chat.error" data-code={load.code}>
                  <Branch>
                    {`${t('task.chat.failed', { reason: error(load.code!).title })} `}
                    <button
                      type="button"
                      className={`${LINE_BUTTON} underline`}
                      onClick={() => void loadChat(app.tasks, task.task_id)}
                      data-testid="chat.reload"
                    >
                      {t('task.chat.reload')}
                    </button>
                  </Branch>
                </div>
              )}
              <ExpiredNote task={task.task_id} color={CLAUDE.inactive} />
              <Timeline
                listId="task.chat"
                pages={taskPages(task.org_id, task.task_id)}
                look="claude"
                working={working}
                withdrawn={withdrawn}
                items={shown}
                paging={paging}
                empty={t(load?.status === 'loading' ? 'task.chat.loading' : 'task.chat.empty')}
              />
            </div>
          </div>
          {/* scrolled away from the newest line: the way back, over the lower edge of the protocol */}
          {away && (
            <button
              type="button"
              className="absolute bottom-2 right-4 min-h-11 rounded border px-3 text-sm"
              style={{ background: THEME.background, color: CLAUDE.permission, borderColor: RULE_COLOR }}
              onClick={toNewest}
              data-testid="task.terminal.newest"
            >
              {`↓ ${t('chat-list.latest')}`}
            </button>
          )}
        </div>
        {/* at most 40 % of the height, scrolled on its own: long queued prompts never push the input out of view; a
            region a keyboard reaches, so it scrolls also while it holds nothing focusable (other people's prompts),
            and as a focusable element at least 44 pixels high (06-web.md section 12) */}
        <div
          className="flex max-h-[40vh] min-h-11 flex-col gap-5 overflow-y-auto px-2 pt-5 text-sm empty:hidden"
          role="region"
          aria-label={t('claude.above-input')}
          tabIndex={0}
          data-testid="claude.above-input"
        >
          {starting &&
            (writer ? (
              <TerminalStart
                task={task}
                onRetry={async () => {
                  await retryPrompt(app.tasks, task);
                }}
              />
            ) : (
              <TerminalStart task={task} />
            ))}
          {working && !starting && <Spinner since={since} />}
          <ModelAccessCard task={task} main={main} userId={userId} look="claude" />
          <PromptQueue task={task} writer={writer} prompts={promptCount(items)} look="claude" texts={texts} />
        </div>
        <div ref={input} className="px-2 text-sm">
          {writer && <ClaudeInput composer={composer} />}
          {/* the mentions of the prompt sent here, as the chat says them (WM-17): whom the hub mentioned and skipped, or
              the failure with "Try again"; the prompt takes the focus back */}
          {writer && (
            <ComposerMentions
              task={task}
              composer={composer}
              prompt={() => input.current!.querySelector<HTMLElement>('[data-testid="chat.composer.prompt"]')}
            />
          )}
          {!writer && (
            <ClaudeLine color={RULE_COLOR} testId="chat.read-only">
              {t('task.chat.read-only')}
            </ClaudeLine>
          )}
          <StatusLine
            detailed={detailed}
            onToggle={() => setDetailed((shown) => !shown)}
            interrupt={working && writer}
            mode={writer && main !== null}
          />
        </div>
      </section>
    </DetailedContext.Provider>
  );
  return <AgentContext.Provider value={text.agent(code)}>{view}</AgentContext.Provider>;
}

export function TerminalTab({ taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const task = useStore((state) => state.tasks.tasks[taskId] ?? null, app.store);
  return task === null ? null : <ClaudeCodeView task={task} />;
}
