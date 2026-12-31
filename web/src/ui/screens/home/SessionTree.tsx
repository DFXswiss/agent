// The agents of a task in the situation view (06-web.md sections 4.0 and 4.0a, ADR-076 section 4, ADR-095): loaded
// only when an entry is opened, the ten newest of the hub's list (`GET /v1/tasks/{task}/sessions`), the main agent with
// its subagents indented below the agent they report to, each with its handle (`#42`, `#42.1.2`), its state, the person
// whose instruction started it ("triggered by"), a subagent's purpose where the browser can open the sealed parameters
// of its `subagent.request`, and the GitHub identity of a subagent that acts with another one than the task. An agent
// whose parent is not among the ten stands at the top with its own handle (`partialTree`). With more of them one link
// with the hub's number leads to every agent of the task, the list page of its sessions.
import { useEffect, useMemo, useState } from 'react';
import { taskNumber } from '../../../core/agents/name';
import { OPERATION_KINDS } from '../../../core/operations/kinds';
import {
  flatten,
  indentLevel,
  nodeHandle,
  ownIdentity,
  partialTree,
  type SessionNode,
} from '../../../core/sessions/tree';
import { loadNewestSessions, type NewestSessions, SESSIONS_COUNTED } from '../../../core/sessions/newest';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { pullOnce } from '../../../core/tasks/pull';
import { sendErrorCode } from '../../../core/tasks/send';
import '../../../core/i18n/lazy/mainagent';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { useShownState } from '../../hooks/useShownState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { RoleBadge } from '../../profiles/RoleBadge';
import { useAppEnv } from '../../shell/context';
import { IdentityName } from '../../settings/sections/github/identities';
import { TriggeredBy } from '../../task-tabs/people';
import { originOf, Purpose } from '../session/children/Purpose';

/** Indentation by `indentLevel` (static classes, `INDENT_LEVELS` + 1 entries). */
const INDENT = ['', 'ml-4 sm:ml-6', 'ml-8 sm:ml-12', 'ml-12 sm:ml-20', 'ml-16 sm:ml-24'];

/** Who a node is, with its handle when the task has a number. */
export function nodeLabel(
  t: (key: string, params?: Record<string, string>) => string,
  node: SessionNode,
  number: number | null,
) {
  const handle = nodeHandle(node, number);
  if (node.depth === 0) return handle === null ? t('attention.tree.main') : `${t('attention.tree.main')} ${handle}`;
  return t('attention.tree.subagent', { path: handle ?? node.path.join('.') });
}

/** One agent of the tree with what its row shows. */
interface AgentNode {
  readonly node: SessionNode;
  readonly row: TaskRow;
  readonly number: number | null;
  readonly orgName: string | null;
}

const nodeKey = (item: AgentNode): string => item.node.entry.row.session_id;

function NodeRow({ item }: RowProps<AgentNode>) {
  const { t } = useI18n();
  const { node, row, number, orgName } = item;
  const session = node.entry.row;
  const origin = originOf(node.entry);
  const identity = ownIdentity(node, row.github_identity ?? null);
  const shown = useShownState(session.session_id, session.state, session.task_id);
  return (
    <div
      className={`flex flex-wrap items-center gap-2 text-sm ${INDENT[indentLevel(node.depth)]}`}
      data-testid="attention.tree.node"
      data-depth={node.depth}
      data-session={session.session_id}
      data-handle={nodeHandle(node, number) ?? ''}
    >
      <span>{nodeLabel(t, node, number)}</span>
      <span
        className="rounded bg-gray-100 px-2 text-xs text-gray-800"
        data-testid="attention.tree.state"
        data-state={shown}
      >
        {t(`task.state.${shown}`)}
      </span>
      <RoleBadge session={session.session_id} />
      <TriggeredBy org={row.org_id} user={session.triggered_by} testId="attention.tree.triggered-by" />
      {identity !== null && (
        <span className="text-xs text-gray-700" data-testid="attention.tree.identity">
          {t('mainagent.tree.identity')} <IdentityName id={identity} orgName={orgName} />
        </span>
      )}
      {node.depth > 0 && origin !== null && <Purpose wg={row.wg_id} operation={origin} child={session.session_id} />}
    </div>
  );
}

type Status =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly found: NewestSessions }
  | { readonly kind: 'error'; readonly code: string };

export function SessionTree({
  row,
  subagents,
  orgName,
}: {
  readonly row: TaskRow;
  /** The hub's number of the task's subagents: when it changes the list is read again. */
  readonly subagents: number;
  readonly orgName: string | null;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const task = row.task_id;
  const [status, setStatus] = useState<Status>({ kind: 'loading' });
  useEffect(() => {
    let live = true;
    loadNewestSessions(app.tasks, task, OVERVIEW_LIMIT).then(
      (found) => live && setStatus({ kind: 'ready', found }),
      // a failed read again keeps the agents of the last good one
      (failure: unknown) =>
        live && setStatus((last) => (last.kind === 'ready' ? last : { kind: 'error', code: sendErrorCode(failure) })),
    );
    return () => {
      live = false;
    };
  }, [app, task, subagents]);
  useEffect(() => {
    // the purposes of the subagents (the sealed parameters of their `subagent.request`)
    pullOnce(app.tasks, row.org_id, row.wg_id, { kinds: OPERATION_KINDS, task }).catch(() => 0);
  }, [app, task, row.org_id, row.wg_id]);
  const sessions = useStore((state) => state.tasks.sessions, app.store);
  const found = status.kind === 'ready' ? status.found : null;
  const items = useMemo(() => {
    const entries = (found?.ids ?? []).flatMap((id) => sessions[id] ?? []);
    const number = taskNumber(row);
    return flatten(partialTree(entries)).map((node): AgentNode => ({ node, row, number, orgName }));
  }, [found, sessions, row, orgName]);
  return (
    <div className="flex flex-col gap-1 px-2 pb-2" data-testid="attention.tree" data-status={status.kind}>
      {status.kind === 'loading' && <p className="text-sm text-gray-600">{t('attention.tree.loading')}</p>}
      {status.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="attention.tree.error">
          {error(status.code).title}
        </p>
      )}
      {found !== null && items.length === 0 && <p className="text-sm text-gray-600">{t('attention.tree.empty')}</p>}
      {found !== null && items.length > 0 && (
        <Overview
          total={found.total}
          bound={SESSIONS_COUNTED}
          more={found.more}
          allTo={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(task)}/sessions`}
          testId="attention.tree.all"
        >
          <OverviewList
            items={items}
            getKey={nodeKey}
            Row={NodeRow}
            label={t('attention.tree.label')}
            limit={OVERVIEW_LIMIT}
            testId="attention.tree.list"
          />
        </Overview>
      )}
    </div>
  );
}
