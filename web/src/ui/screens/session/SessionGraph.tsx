// The card "Sessions" at the top of the session page (06-web.md, the route `/o/:org/s/:session`; the DFX Work design,
// the prototype's `pages/task.js`): its title with the number of the task's sessions, "Show all" and "Back to the
// task" in its head. Collapsed - as the page opens - it shows the path from the main session of the task down to the
// page's own session: the sessions above as links named as the task tab "Sessions" names them (`sessionName`, with the
// handle where the task has a number), then the page's session with its state. "Show all" expands the whole tree of
// the task's sessions: the one implementation of that tree, `TaskSessionTree` of the task tab "Sessions" (rule E-61: one
// implementation, shown on the task tab and, collapsed, on the session page), with the page's session marked; "Hide"
// collapses it again. The path is read from the session rows the store holds (`parent_session_id`,
// `core/sessions/tree.ts`); nothing is counted or derived here but the length of the tree.
import { useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { taskNumber } from '../../../core/agents/name';
import { formatNumber } from '../../../core/i18n';
import { flatten, nodeHandle, type SessionNode, sessionMeta, sessionTree } from '../../../core/sessions/tree';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { sessionName, SessionState, TaskSessionTree, useSessionCount } from '../../task-tabs/sessions/SessionsTab';
import { CARD, CARD_HEAD, CARD_TITLE, COUNT, QUIET, TOOLS } from '../task/look';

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
  const { t, locale } = useI18n();
  const titleId = useId();
  const treeId = useId();
  const [open, setOpen] = useState(false);
  const { org_id: org, task_id: task, session_id: current } = entry.row;
  const sessions = useStore((state) => state.tasks.sessions, app.store);
  const path = useMemo(() => sessionPath(flatten(sessionTree(sessions, task)), current), [sessions, task, current]);
  const count = useSessionCount(task);
  // the names of the task tab "Sessions": with the handle where the task has a number
  const number = useStore((state) => {
    const row = state.tasks.tasks[task];
    return row === undefined ? null : taskNumber(row);
  }, app.store);
  const label = (node: SessionNode) => sessionName(t, node, nodeHandle(node, number));
  const taskPath = `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`;
  return (
    <section className={CARD} aria-labelledby={titleId} data-testid="session.graph" data-open={open}>
      <div className={CARD_HEAD}>
        <h2 id={titleId} className={CARD_TITLE}>
          {t('session.graph.title')}
        </h2>
        <span className={COUNT} data-testid="session.graph.count">
          {formatNumber(count, locale)}
        </span>
        <div className={`${TOOLS} gap-4`}>
          <button
            type="button"
            className={QUIET}
            aria-expanded={open}
            aria-controls={treeId}
            onClick={() => setOpen((shown) => !shown)}
            data-testid="session.graph.all"
          >
            {t(open ? 'session.graph.hide' : 'session.graph.show')}
          </button>
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
            to={taskPath}
            data-testid="session.back"
          >
            {t('session.back')}
          </Link>
        </div>
      </div>
      {/* collapsed: the path down to the page's session, which ends with its state */}
      {!open && path.length > 0 && (
        <nav className="px-4 pb-4" aria-label={t('session.graph.path')} data-testid="session.graph.path">
          <ol className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
            {path.map((node, index) =>
              index < path.length - 1 ? (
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
              ) : (
                <li
                  key={node.entry.row.session_id}
                  className="flex min-w-0 flex-wrap items-center gap-2"
                  aria-current="page"
                  data-testid="session.graph.current"
                >
                  <span className="font-semibold text-gray-900">{label(node)}</span>
                  <SessionState state={node.entry.row.state} />
                </li>
              ),
            )}
          </ol>
        </nav>
      )}
      {/* expanded: the whole tree, the one implementation of the task tab "Sessions" */}
      <div id={treeId} hidden={!open} data-testid="session.graph.tree">
        {open && <TaskSessionTree orgId={org} taskId={task} current={current} />}
      </div>
    </section>
  );
}
