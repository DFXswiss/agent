// The card "Agent" of the tab "Details" (the DFX Work design, the prototype's `pages/task.js`): the task's model
// (`TaskModel`), how the task is handled (`TaskHandling`), its main session as a link to the session page with its short
// ID and its state (the ring and word of the task tab "Sessions", `SessionState`), and its monitor (`TaskMonitor`), each
// a part of the one card. The parts keep their own reads, rights and requests; the card only groups them.
import type { ReactNode } from 'react';
import { useId } from 'react';
import { Link } from 'react-router-dom';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { ShortId } from '../../calm/ShortId';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, PART } from '../../screens/task/look';
import { useAppEnv } from '../../shell/context';
import { SessionState } from '../sessions/SessionsTab';

/** The task's main session: its name as a link, its short ID and its state (nothing before it has one). */
function MainSession({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = row.main_session_id;
  const state = useStore((store) => (id === null ? null : (store.tasks.sessions[id]?.row.state ?? null)), app.store);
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
        {state !== null && <SessionState state={state} />}
      </div>
    </div>
  );
}

export function AgentCard({
  row,
  model,
  handling,
  monitor,
}: {
  readonly row: TaskRow;
  readonly model: ReactNode;
  readonly handling: ReactNode;
  readonly monitor: ReactNode;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    <section className={CARD} aria-labelledby={id} data-testid="task.details.agent-card">
      <div className={CARD_HEAD}>
        <h2 id={id} className={CARD_TITLE}>
          {t('task.details.agent-card')}
        </h2>
      </div>
      <div className={CARD_BODY}>
        {model}
        {handling}
        <MainSession row={row} />
        {monitor}
      </div>
    </section>
  );
}
