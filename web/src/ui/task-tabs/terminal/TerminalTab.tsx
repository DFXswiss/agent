// Tab "Claude Code" of a task (06-web.md section 5.2a, KONZEPT E-43 and E-46, ADR-105): in the browser the task looks
// like Claude Code started locally – dark, in a terminal font, in Claude Code's colours, with the one input at the
// bottom. What it shows is the task's text protocol (E-46: the platform stores and transmits text only, there is no
// terminal recording): the timeline of the chat (`core/chat/timeline.ts`, the rows of `ui/task-tabs/chat/Timeline.tsx`)
// with the prompts, the outputs, the tool calls with input and result, the hook decisions, the file changes and the
// status and error lines, newest at the bottom; earlier pages on demand.
//
// Below the protocol the one input (`ClaudeInput`, docked): prompts stay signed `prompt` events delivered by the runner
// (ADR-025). Until the main session works – and after its start failed – the start is shown as lines above the
// protocol (`TerminalStart`, with "Retry" for writers). After a resume or failover the protocol continues with the new
// main session. The model access card and the queue of waiting instructions appear as in the chat; readers see the
// protocol and a quiet "You have read access".
//
// The tab is the full view of the session in text (ADR-105 addendum, the owner's decision of 2026-12-01: "ich will das
// volle claude code, aber in text"): the same text log as the chat (`selectTimeline`), plus every hook decision and the
// summaries of the routine ones (`full`), which the chat leaves out. Long tool inputs and results are folded; their
// whole text is shown on demand ("Show more", "Download").
//
// A local session (KONZEPT E-47, ADR-308 section 8) runs on its starter's own Mac and is never recorded as a terminal
// (KONZEPT E-46): this tab shows its text protocol like every other. While it lives it takes no prompts (the hub
// refuses them, `session_local`); its starter writes text messages in the same input (`useComposer` sends them as
// `session.input`, as the chat does) and sees the command that reopens the session locally; every other reader gets
// no input and a line saying who may write.
import { useMemo } from 'react';
import { loadChat } from '../../../core/chat/actions';
import { promptCount } from '../../../core/chat/queue';
import { selectTimeline } from '../../../core/chat/timeline';
import { localSession } from '../../../core/sessions/input';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { settled } from '../../../core/tasks/countdown';
import { retryPrompt } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useOrgView } from '../../screens/tasks/hooks';
import { useAppEnv } from '../../shell/context';
import { useComposer } from '../chat/ChatComposer';
import { ModelAccessCard } from '../chat/ModelAccessCard';
import { PromptQueue } from '../chat/PromptQueue';
import { Timeline } from '../chat/Timeline';
import { useChatPaging } from '../chat/useChatPaging';
import { ClaudeInput } from './ClaudeInput';
import { TerminalStart } from './TerminalStart';
import { FONT_FAMILY, RULE_COLOR, THEME } from './theme';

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
  const { state, userId } = useOrgView(task.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, task.wg_id);
  const composer = useComposer(task, main);
  // the start of the main session stays visible until it works or failed
  const failed = main === null ? task.state === 'failed' : main.row.state === 'failed';
  const starting = !settled(task, main) || failed;
  const muted = 'px-2 font-mono text-sm';
  const { local, live, typing } = localSession(main, userId);
  // a live local session takes no prompts (the hub refuses them, `session_local`), only its starter's text messages
  const prompting = writer && !live;
  return (
    <section
      className="claude-protocol flex min-h-0 flex-1 flex-col"
      style={{ background: THEME.background, color: THEME.foreground, fontFamily: FONT_FAMILY }}
      aria-label={t('task.terminal.label')}
      data-testid="task.terminal"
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
      <div className="min-h-0 flex-1 overflow-y-auto px-2 py-1 text-sm" data-testid="task.terminal.protocol">
        {load?.status === 'error' && (
          <p style={{ color: THEME.brightRed }} role="alert" data-testid="chat.error" data-code={load.code}>
            {`⎿ ${t('task.chat.failed', { reason: error(load.code!).title })} `}
            <button
              type="button"
              className="min-h-11 underline"
              onClick={() => void loadChat(app.tasks, task.task_id)}
              data-testid="chat.reload"
            >
              {t('task.chat.reload')}
            </button>
          </p>
        )}
        <Timeline
          listId="task.chat"
          items={items}
          paging={paging}
          empty={t(load?.status === 'loading' ? 'task.chat.loading' : 'task.chat.empty')}
        />
      </div>
      <ModelAccessCard task={task} main={main} userId={userId} />
      <PromptQueue task={task} writer={writer} prompts={promptCount(items)} />
      {(prompting || typing) && <ClaudeInput composer={composer} />}
      {local && (
        <p
          className={muted}
          style={{ color: RULE_COLOR }}
          data-testid="task.terminal.local-session"
          data-typing={typing}
        >
          {typing
            ? t('task.terminal.local-session.reopen', { session: task.main_session_id! })
            : t('task.terminal.local-session.read-only')}
        </p>
      )}
      {!writer && !local && (
        <p className={muted} style={{ color: RULE_COLOR }} data-testid="chat.read-only">
          {t('task.chat.read-only')}
        </p>
      )}
    </section>
  );
}

export function TerminalTab({ taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const task = useStore((state) => state.tasks.tasks[taskId] ?? null, app.store);
  return task === null ? null : <ClaudeCodeView task={task} />;
}
