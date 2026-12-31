// The card "Sessions" at the top of the session page (06-web.md, the route `/o/:org/s/:session`; the DFX Work design,
// the prototype's `pages/task.js`): the path from the main session of the task down to the page's own session - the
// sessions above as links named as the task tab "Sessions" names them (`sessionName`, with the handle where the task
// has a number), then the page's session with its state - and "Show all {n}" with the hub's number of the task's
// sessions, which leads to their list page (`screens/task/SessionsScreen.tsx`) with this session marked; "Back to the
// task" stands in its head. The path is read from the session rows the store holds (`parent_session_id`,
// `core/sessions/tree.ts`); nothing is counted or derived here.
import { useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { taskNumber } from '../../../core/agents/name';
import { flatten, nodeHandle, type SessionNode, sessionMeta, sessionTree } from '../../../core/sessions/tree';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { loadTaskSessions, TASK_SESSIONS_COUNTED } from '../../../core/tasks/sessions';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { sessionName, sessionsPath, SessionState } from '../../task-tabs/sessions/SessionsTab';
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';

/** The hub's number of the sessions of `task`; null while it is not read and when the hub names none, never the number
 *  of the task shown before. It is read again when the store holds another number of the task's sessions (`known`) and
 *  after every reconnect. */
function useSessionTotal(task: string, known: number): number | null {
  const { app } = useAppEnv();
  const round = useStore((state) => state.operations.round, app.store);
  const [read, setRead] = useState<{ readonly task: string; readonly total: number | null } | null>(null);
  useEffect(() => {
    let live = true;
    // a failed read leaves the link without a number
    loadTaskSessions(app.tasks, task, 1).then(
      (page) => live && setRead({ task, total: page.total }),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, task, known, round]);
  return read?.task === task ? read.total : null;
}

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
  const nodes = useMemo(() => flatten(sessionTree(sessions, task)), [sessions, task]);
  // the last ones of a path deeper than a list beside other content may be
  const path = useMemo(() => sessionPath(nodes, current).slice(-OVERVIEW_LIMIT), [nodes, current]);
  const total = useSessionTotal(task, nodes.length);
  // the names of the task tab "Sessions": with the handle where the task has a number
  const number = useStore((state) => {
    const row = state.tasks.tasks[task];
    return row === undefined ? null : taskNumber(row);
  }, app.store);
  const label = (node: SessionNode) => sessionName(t, node, nodeHandle(node, number));
  const taskPath = `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`;
  return (
    <Card
      title={t('session.graph.title')}
      titleId={titleId}
      testId="session.graph"
      tools={
        <Link
          className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
          to={taskPath}
          data-testid="session.back"
        >
          {t('session.back')}
        </Link>
      }
    >
      {/* the path down to the page's session, which ends with its state */}
      {path.length > 0 && (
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
                  <SessionState session={node.entry.row.session_id} state={node.entry.row.state} />
                </li>
              ),
            )}
          </ol>
        </nav>
      )}
      <div className="px-4 pb-4">
        <Overview
          total={total}
          bound={TASK_SESSIONS_COUNTED}
          more
          limit={1}
          allTo={sessionsPath(org, task)}
          filters={{ session: current }}
          testId="session.graph"
          inner
        />
      </div>
    </Card>
  );
}
