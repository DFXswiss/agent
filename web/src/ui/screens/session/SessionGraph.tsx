// The card "Sessions" at the top of the session page (06-web.md, the route `/o/:org/s/:session` of section 1; the DFX
// Work design): the sessions above the page's own, from the main session of the task down, each a plain link named as
// the task tab "Sessions" names it (`sessionName`, with the handle where the task has a number; the page's session
// itself is the page's heading). The whole tree of the task's sessions with their states keeps its one place, the task
// tab "Sessions" (`task-tabs/sessions/SessionsTab.tsx`): "Show all" leads there, and "Back to the task" to the task.
// The path is read from the session rows the store holds (`parent_session_id`, `core/sessions/tree.ts`); nothing is
// counted or derived here.
import { useId, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { taskNumber } from '../../../core/agents/name';
import { flatten, nodeHandle, type SessionNode, sessionMeta, sessionTree } from '../../../core/sessions/tree';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { sessionName } from '../../task-tabs/sessions/SessionsTab';

const ACT =
  'inline-flex min-h-11 items-center rounded-lg px-2 text-sm font-medium text-blue-800 hover:underline md:min-h-8';

/** The path from the main session to `current` in the task's tree (empty while `current` is not in the tree). The
 *  nodes come from `sessionTree`, which is built from the roots down, so every parent chain ends at a root. */
export function sessionPath(nodes: readonly SessionNode[], current: string): SessionNode[] {
  const byId = new Map(nodes.map((node) => [node.entry.row.session_id, node]));
  const path: SessionNode[] = [];
  let node = byId.get(current);
  while (node !== undefined) {
    path.unshift(node);
    const parent = sessionMeta(node.entry).parent;
    node = parent === null ? undefined : byId.get(parent);
  }
  return path;
}

export function SessionGraph({ entry }: { readonly entry: SessionEntry }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const titleId = useId();
  const { org_id: org, task_id: task, session_id: current } = entry.row;
  const sessions = useStore((state) => state.tasks.sessions, app.store);
  const path = useMemo(() => sessionPath(flatten(sessionTree(sessions, task)), current), [sessions, task, current]);
  const ancestors = path.slice(0, -1);
  // the names of the task tab "Sessions", where the card's "Show all" leads: with the handle where the task has a number
  const number = useStore((state) => {
    const row = state.tasks.tasks[task];
    return row === undefined ? null : taskNumber(row);
  }, app.store);
  const label = (node: SessionNode) => sessionName(t, node, nodeHandle(node, number));
  const taskPath = `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`;
  return (
    <section
      className="flex min-w-0 flex-col gap-4 rounded-xl border border-gray-200 bg-white p-4"
      aria-labelledby={titleId}
      data-testid="session.graph"
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <h2 id={titleId} className="text-lg font-bold tracking-tight text-gray-900">
          {t('session.graph.title')}
        </h2>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Link className={ACT} to={`${taskPath}?tab=sessions`} data-testid="session.graph.all">
            {t('session.graph.show')}
          </Link>
          <Link className={ACT} to={taskPath} data-testid="session.back">
            {t('session.back')}
          </Link>
        </div>
      </div>
      {/* the sessions above the page's own, each a plain link; the page's session itself is named by the page's heading
          with its state, once */}
      {ancestors.length > 0 && (
        <nav aria-label={t('session.graph.path')} data-testid="session.graph.path">
          <ol className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
            {ancestors.map((node) => (
              <li key={node.entry.row.session_id} className="flex min-w-0 items-center gap-2">
                <Link
                  className="inline-flex min-h-11 items-center text-gray-600 hover:text-blue-800 md:min-h-8"
                  to={`/o/${encodeURIComponent(org)}/s/${encodeURIComponent(node.entry.row.session_id)}`}
                  data-testid="session.graph.step"
                >
                  {label(node)}
                </Link>
                <span aria-hidden="true" className="text-gray-500">
                  ›
                </span>
              </li>
            ))}
          </ol>
        </nav>
      )}
    </section>
  );
}
