// The account's audit as the card "Security activity" and its list page show it (11-agent-access.md section 7): the
// rows read page by page (`usePagedList`), each with time, action, result and who: "by you", "by agent <name>" (one of
// the user's own agents, name from its sealed label) or "by agent". The agent names of all rows come from one selector.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { loadAccountAudit } from '../../../../core/agents/activity';
import { loadAgents } from '../../../../core/agents/list';
import { exactTime, relativeTime } from '../../../../core/calm/time';
import { localTimeZone } from '../../../../core/i18n';
import '../../../../core/i18n/lazy/agents';
import { agentMarker, type AuditRow } from '../../../../core/monitoring/audit';
import type { AskedView } from '../../../calm/useHubView';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowAttributes, RowProps } from '../../../lists/WindowedList';
import { agentNamesSelector, agentsOf } from '../../../screens/audit/select';
import { usePagedList } from '../../../screens/members/usePagedList';
import { useAppEnv } from '../../../shell/context';

export const ACTIVITY_PATH = '/settings/activity';

export interface ActivityItem {
  readonly row: AuditRow;
  /** `agentMarker`: undefined without agent, null for an agent that is not the user's. */
  readonly agent: string | null | undefined;
}

const seqOf = (row: AuditRow): string => String(row.seq);
export const activityKey = (item: ActivityItem): string => seqOf(item.row);

export const activityAttributes = (item: ActivityItem): RowAttributes => ({
  'data-testid': 'agents.activity.row',
  'data-action': item.row.action,
});

export function ActivityRow({ item }: RowProps<ActivityItem>) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const { row, agent } = item;
  const who =
    agent === undefined
      ? t('agents.activity.by-you')
      : agent === null
        ? t('agents.activity.by-unknown-agent')
        : t('agents.activity.by-agent', { name: agent });
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
      <time
        className="font-mono text-xs text-gray-500"
        dateTime={row.at}
        title={exactTime(Date.parse(row.at), { locale, timeZone: localTimeZone() })}
      >
        {relativeTime(Date.parse(row.at), { locale, timeZone: localTimeZone(), now: app.tasks.now() })}
      </time>
      <code className="font-mono text-xs text-gray-700">{row.action}</code>
      <span data-testid="agents.activity.row.result">{t(`audit.result.${row.result}`)}</span>
      <span className={agent === undefined ? 'text-gray-600' : 'font-semibold'} data-testid="agents.activity.row.who">
        {who}
      </span>
    </div>
  );
}

const NO_ROWS: readonly AuditRow[] = [];

/** The account's audit newest first, `limit` a page (the page of the list page without one), or in the view the list page
 *  asks for. */
export function useActivity(limit?: number, asked?: AskedView) {
  const { app } = useAppEnv();
  const { view, took } = asked ?? {};
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadAccountAudit(app.client, before, limit, view);
      return took?.(page) ?? page;
    },
    [app, limit, view, took],
  );
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((value) => value + 1), []);
  const list = usePagedList(read, seqOf, turn);
  // the names of the agents, unless the shell has read them already
  useEffect(() => {
    if (app.store.getState().agents.status === 'idle') void loadAgents(app.tasks);
  }, [app]);
  const loaded = list.rows ?? NO_ROWS;
  const agentIds = useMemo(() => agentsOf(loaded), [loaded]);
  const agentsKey = agentIds.join(' ');
  const agents = useStore(
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `agentsKey` names the agents
    useMemo(() => agentNamesSelector(agentIds), [agentsKey]),
    app.store,
  );
  const items = useMemo(
    () => loaded.map((row): ActivityItem => ({ row, agent: agentMarker(row, (id) => agents.get(id)!) })),
    [loaded, agents],
  );
  return { list, items, reload };
}
