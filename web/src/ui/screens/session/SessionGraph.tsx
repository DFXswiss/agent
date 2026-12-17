// The card "Sessions" at the top of the session page (06-web.md section 5.5; the DFX Work design): the sessions of the
// task the page's session belongs to. Collapsed (the default) it shows the path from the main session to this session,
// each step a link; "Show all" opens the whole tree of the task's sessions – every session a link with its state, nested
// by `parent_session_id` – in a list of its own height that scrolls inside the card, so a task with 30 or more
// sessions keeps the page calm. The head counts the task's sessions and holds the link back to the task. The tree is the
// one of the task's tab "Sessions" (`core/sessions/tree.ts`); nothing is derived here.
import { useId, useMemo, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { flatten, indentLevel, type SessionNode, sessionMeta, sessionTree } from '../../../core/sessions/tree';
import type { SessionEntry } from '../../../core/store/slices/tasks';
import { formatNumber } from '../../../core/i18n';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { type RowAttributes, type RowProps, WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { MAX_ROWS, PAGE, SessionState, WINDOW } from '../../task-tabs/sessions/SessionsTab';

const ACT =
  'inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-blue-800 hover:underline md:min-h-8';

function useLabel(): (node: Pick<SessionNode, 'depth' | 'path'>) => string {
  const { t } = useI18n();
  return (node) =>
    node.depth === 0 ? t('session.graph.main') : t('task.chat.subagent', { path: node.path.join('.') });
}

/** One session of the tree: the node, whether it is the page's session, and its address. */
interface Item {
  readonly node: SessionNode;
  readonly current: boolean;
  readonly href: string;
}

const itemKey = (item: Item): string => item.node.entry.row.session_id;
const sameItem = (a: Item, b: Item): boolean => a.node === b.node && a.current === b.current && a.href === b.href;

/** Indentation of a subagent by its depth (static classes, `indentLevel`: deeper rows keep the last one). */
const INDENT: readonly string[] = [
  '',
  'ml-4 border-l border-gray-200 pl-2',
  'ml-8 border-l border-gray-200 pl-2',
  'ml-12 border-l border-gray-200 pl-2',
  'ml-16 border-l border-gray-200 pl-2',
];

const attributes = (item: Item): RowAttributes => ({
  className: `min-w-0 ${INDENT[indentLevel(item.node.depth)]!}`,
  'data-testid': 'session.graph.item',
  'data-session': itemKey(item),
  'data-depth': item.node.depth,
});

function GraphItem({ item }: RowProps<Item>) {
  const label = useLabel();
  return (
    <Link
      className="flex min-h-11 min-w-0 items-center justify-between gap-4 rounded px-2 hover:bg-gray-50 aria-[current=page]:bg-blue-50 aria-[current=page]:font-semibold md:min-h-9"
      to={item.href}
      aria-current={item.current ? 'page' : undefined}
    >
      <span className="min-w-0 truncate">{label(item.node)}</span>
      <SessionState state={item.node.entry.row.state} />
    </Link>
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
  const nodes = useMemo(() => flatten(sessionTree(sessions, task)), [sessions, task]);
  const byId = useMemo(() => new Map(nodes.map((node) => [node.entry.row.session_id, node])), [nodes]);
  const path: SessionNode[] = [];
  for (let node = byId.get(current); node !== undefined && path.length <= nodes.length;) {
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
          // depth first, the depth indents a row; many sessions are a windowed list (ADR-086 section 1)
          <WindowedList
            listId="session.graph"
            items={nodes.map((node): Item => ({
              node,
              current: node.entry.row.session_id === current,
              href: href(node.entry.row.session_id),
            }))}
            getKey={itemKey}
            Row={GraphItem}
            same={sameItem}
            newest="start"
            size={WINDOW}
            page={PAGE}
            maxRows={MAX_ROWS}
            as="ul"
            className="flex min-w-0 flex-col"
            rowHeight="sm"
            rowAttributes={attributes}
            testId="session.graph.list"
          />
        )}
      </nav>
    </section>
  );
}
