// The card "Agent" of the tab "Details" (the DFX Work design, the prototype's `pages/task.js`): the task's main agent with
// its state line (`TaskAgentLines`), the task's model (`TaskModel`), how the task is handled (`TaskHandling`), when its main
// session compacts its conversation (`TaskCompaction`), that session as a link to the session page with its short ID and its state (the ring and word of the task tab "Sessions",
// `SessionState`) and, with the task at a glance, its subagents at work (`GlanceSubagents`), its monitor
// (`TaskMonitor`) and what the agent is set to (`TaskAgentSettings`: GitHub identity, rights profile, working modes),
// each a part of the one card. The parts keep their own reads, rights and requests; the card only
// groups them.
import type { ReactNode } from 'react';
import { useId } from 'react';
import { Link } from 'react-router-dom';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { ShortId } from '../../calm/ShortId';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useGlanceNow } from '../../screens/task/glance/context';
import { GlanceSubagents } from '../../screens/task/glance/TaskGlance';
import { Card } from '../../calm/Card';
import { CARD_BODY, PART } from '../../screens/task/look';
import { useAppEnv } from '../../shell/context';
import { SessionState } from '../sessions/SessionsTab';

/** The task's main session: its name as a link, its short ID, its state and its subagents at work (nothing before it
 *  has one). */
function MainSession({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const glance = useGlanceNow();
  const id = row.main_session_id;
  const session = useStore((store) => (id === null ? null : (store.tasks.sessions[id]?.row ?? null)), app.store);
  if (id === null) return null;
  return (
    <div className={PART} data-testid="task.details.main-session">
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <Link
          className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
          to={`/o/${encodeURIComponent(row.org_id)}/s/${encodeURIComponent(id)}`}
          data-testid="task.details.main-session.link"
        >
          {t('task.sessions.main')}
        </Link>
        <ShortId id={id} testId="task.details.main-session.id" />
        {session !== null && <SessionState row={session} />}
      </div>
      {glance !== null && <GlanceSubagents glance={glance} />}
    </div>
  );
}

export function AgentCard({
  row,
  agent,
  model,
  handling,
  compaction,
  monitor,
  settings,
}: {
  readonly row: TaskRow;
  readonly agent: ReactNode;
  readonly model: ReactNode;
  readonly handling: ReactNode;
  readonly compaction: ReactNode;
  readonly monitor: ReactNode;
  readonly settings: ReactNode;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    <Card title={t('task.details.agent-card')} titleId={id} headBelow={16} testId="task.details.agent-card">
      <div className={CARD_BODY}>
        <div className={PART}>{agent}</div>
        {model}
        {handling}
        {compaction}
        <MainSession row={row} />
        {monitor}
        {settings}
      </div>
    </Card>
  );
}
