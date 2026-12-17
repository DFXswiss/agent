// The card "Sessions" at the top of the session page (06-web.md section 5.5; the DFX Work design): the sessions of the
// task the page's session belongs to. Collapsed (the default) it shows the path from the main session to this session,
// each step a link; "Show all" opens the whole tree of the task's sessions – every session a link with its state, nested
// by `parent_session_id` – in a list of its own height that scrolls inside the card, so a task with 30 or more
// sessions keeps the page calm. The head counts the task's sessions and holds the link back to the task. The tree is the
// one of the task's tab "Sessions" (`core/sessions/tree.ts`); nothing is derived here.
import { useId, useMemo, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { flatten, type SessionNode, sessionMeta, sessionTree } from '../../../core/sessions/tree';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { formatNumber } from '../../../core/i18n';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { SessionState } from '../../task-tabs/sessions/SessionsTab';

const ACT =
  'inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-blue-800 hover:underline md:min-h-8';

function useLabel(): (node: Pick<SessionNode, 'depth' | 'path'>) => string {
  const { t } = useI18n();
  return (node) =>
    node.depth === 0 ? t('session.graph.main') : t('task.chat.subagent', { path: node.path.join('.') });
}

function GraphItem({
  node,
  current,
  href,
}: {
  readonly node: SessionNode;
  readonly current: string;
  readonly href: (session: string) => string;
}) {
  const label = useLabel();
  const id = node.entry.row.session_id;
  return (
    <li className="flex min-w-0 flex-col" data-testid="session.graph.item" data-session={id}>
      <Link
        className="flex min-h-11 min-w-0 items-center justify-between gap-4 rounded px-2 hover:bg-gray-50 aria-[current=page]:bg-blue-50 aria-[current=page]:font-semibold md:min-h-9"
        to={href(id)}
        aria-current={id === current ? 'page' : undefined}
      >
        <span className="min-w-0 truncate">{label(node)}</span>
        <SessionState state={node.entry.row.state} />
      </Link>
      {node.children.length > 0 && (
        <ul className="ml-2 flex min-w-0 flex-col border-l border-gray-200 pl-2">
          {node.children.map((child) => (
            <GraphItem key={child.entry.row.session_id} node={child} current={current} href={href} />
          ))}
        </ul>
      )}
    </li>
  );
}

export function SessionGraph({ entry }: { readonly entry: SessionEntry }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const label = useLabel();
  const { search } = useLocation();
  const [open, setOpen] = useState(false);
  const graphId = useId();
  const { org_id: org, task_id: task, session_id: current } = entry.row;
  const sessions = useStore((state) => state.tasks.sessions, app.store);
  const roots = useMemo(() => sessionTree(sessions, task), [sessions, task]);
  const nodes = useMemo(() => flatten(roots), [roots]);
  const byId = useMemo(() => new Map(nodes.map((node) => [node.entry.row.session_id, node])), [nodes]);
  const path: SessionNode[] = [];
  for (let node = byId.get(current); node !== undefined && path.length <= nodes.length; ) {
    path.unshift(node);
    const parent = sessionMeta(node.entry).parent;
    node = parent === null ? undefined : byId.get(parent);
  }
  const href = (session: string) => `/o/${encodeURIComponent(org)}/s/${encodeURIComponent(session)}${search}`;
  return (
    <section
      className="flex min-w-0 flex-col gap-2 rounded-lg border border-gray-200 bg-white p-4"
      aria-labelledby={`${graphId}-title`}
      data-testid="session.graph"
      data-open={String(open)}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <h2 id={`${graphId}-title`} className="text-base font-semibold">
          {t('session.graph.title')}
        </h2>
        <span className="font-mono text-xs text-gray-500" data-testid="session.graph.count">
          {formatNumber(nodes.length, locale)}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <button
            type="button"
            className={ACT}
            aria-expanded={open}
            aria-controls={`${graphId}-tree`}
            onClick={() => setOpen((value) => !value)}
            data-testid="session.graph.toggle"
          >
            {open ? t('session.graph.hide') : t('session.graph.show')}
          </button>
          <Link
            className={ACT}
            to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`}
            data-testid="session.back"
          >
            {t('session.back')}
          </Link>
        </div>
      </div>
      {!open && (
        <nav aria-label={t('session.graph.path')} data-testid="session.graph.path">
          <ol className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
            {path.map((node, index) =>
              index === path.length - 1 ? (
                <li key={node.entry.row.session_id} className="flex min-w-0 items-center gap-2">
                  <span className="font-semibold" aria-current="page">
                    {label(node)}
                  </span>
                  <SessionState state={node.entry.row.state} />
                </li>
              ) : (
                <li key={node.entry.row.session_id} className="flex min-w-0 items-center gap-2">
                  <Link className="text-gray-900 hover:underline" to={href(node.entry.row.session_id)}>
                    {label(node)}
                  </Link>
                  <span aria-hidden="true" className="text-gray-500">
                    ›
                  </span>
                </li>
              ),
            )}
          </ol>
        </nav>
      )}
      <nav
        id={`${graphId}-tree`}
        aria-label={t('session.graph.label')}
        hidden={!open}
        className="max-h-[480px] min-w-0 overflow-y-auto overscroll-contain"
        data-testid="session.graph.tree"
      >
        {open && (
          <ul className="flex min-w-0 flex-col">
            {roots.map((node) => (
              <GraphItem key={node.entry.row.session_id} node={node} current={current} href={href} />
            ))}
          </ul>
        )}
      </nav>
    </section>
  );
}
