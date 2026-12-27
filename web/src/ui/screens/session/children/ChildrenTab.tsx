// Tab "Children" of the session detail (06-web.md sections 5.3 and 5.5, ADR-088): the ten newest sessions this session
// started itself (`GET /v1/tasks/{task}/sessions?parent=<session>&limit=10`), each with its name ("Subagent 1.2"),
// state, device, model, how many sessions it started in turn (the hub's number) and the purpose the parent requested
// (`subagent.request` parameters of the child's `origin_operation_id`, decrypted in the browser; unverifiable ones are
// shown with their code). Every one opens its own detail, whose tab "Children" shows the next level; "Show all {n}"
// with the hub's number leads to the list page of the task's sessions with this session's own.
import '../../../../core/i18n/lazy/children';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../../core/i18n';
import type { SessionEntry } from '../../../../core/store/slices/tasks';
import { SESSIONS_FIRST, TASK_SESSIONS_COUNTED } from '../../../../core/tasks/sessions';
import { Overview, OverviewList } from '../../../calm/Overview';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import {
  SessionFacts,
  type SessionItem,
  sessionKey,
  sessionName,
  sessionsPath,
  SessionState,
  useSessionItems,
} from '../../../task-tabs/sessions/SessionsTab';
import { originOf, Purpose } from './Purpose';

export { originOf } from './Purpose';

function Child({ item }: RowProps<SessionItem>) {
  const { t, locale } = useI18n();
  const { node, org, handle, started } = item;
  const row = node.entry.row;
  const origin = originOf(node.entry);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <Link
        className="flex min-h-11 flex-wrap items-center gap-2 rounded px-2 py-1 hover:bg-gray-50"
        to={`/o/${encodeURIComponent(org)}/s/${encodeURIComponent(row.session_id)}`}
        data-testid="session.child.link"
      >
        <span className="font-medium">{sessionName(t, node, handle)}</span>
        <SessionState state={row.state} />
        <SessionFacts node={node} />
      </Link>
      {started !== null && started > 0 && (
        <p className="px-2 text-xs text-gray-600" data-testid="session.child.started" data-count={started}>
          {t('task.sessions.started-count', { count: formatNumber(started, locale) })}
        </p>
      )}
      {origin !== null && (
        <div className="px-2">
          <Purpose wg={row.wg_id} operation={origin} child={row.session_id} />
        </div>
      )}
    </div>
  );
}

const attributes = (item: SessionItem) => ({
  'data-testid': 'session.child',
  'data-session': sessionKey(item),
  'data-depth': item.node.depth,
});

export function ChildrenTab({ entry }: { readonly entry: SessionEntry }) {
  const { t, error } = useI18n();
  const { org_id: org, task_id: task, session_id: session } = entry.row;
  const { live, items } = useSessionItems(org, task, SESSIONS_FIRST, null, session);
  const { list, total } = live;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      {list.code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="session.children.failed">
          {t('task.sessions.failed', { reason: error(list.code).title })}
        </p>
      )}
      {items.length === 0 && list.rows === null && list.code === null && (
        <p className="text-sm text-gray-600" data-testid="session.children.loading">
          {t('task.sessions.loading')}
        </p>
      )}
      {items.length === 0 && list.rows !== null && (
        <p className="text-sm text-gray-600" data-testid="session.children.empty">
          {t('children.empty')}
        </p>
      )}
      {items.length > 0 && (
        <Overview
          total={total}
          bound={TASK_SESSIONS_COUNTED}
          more={list.more}
          limit={SESSIONS_FIRST}
          allTo={sessionsPath(org, task)}
          filters={{ parent: session }}
          testId="session.children.overview"
        >
          <OverviewList<SessionItem>
            items={items}
            getKey={sessionKey}
            Row={Child}
            label={t('children.label')}
            limit={SESSIONS_FIRST}
            rowAttributes={attributes}
            testId="session.children"
          />
        </Overview>
      )}
    </div>
  );
}
