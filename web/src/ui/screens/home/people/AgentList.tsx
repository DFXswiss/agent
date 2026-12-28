// The open main agents of one person (06-web.md section 4.0a, ADR-095 section 5), newest activity first, read from
// the hub (`GET /v1/orgs/{org}/main-agents?owner=…`) when the list is shown and again after a reconnect. The
// person's opened row shows the first ten of them and one link with the hub's number of all (`person.agents`) to the
// list of its own, `/o/:org/people/:person` (`PersonAgentsScreen.tsx`), which takes the reading and the row from this
// file (`useAgents`, `AgentRow`). The titles of the loaded agents are pulled once the list rests for `TITLES_MS`.
import { useCallback, useEffect, useMemo } from 'react';
import { loadMainAgents, type Refresh, selectAgentIds } from '../../../../core/agents/ofPerson';
import { agentList } from '../../../../core/agents/state';
import { selectTaskRows } from '../../../../core/attention/view';
import { type OrgState, WG } from '../../../../core/log/state';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import type { AgentList as Agents } from '../../../../core/store/slices/mainAgents';
import type { Directory } from '../../../../core/tasks/directory';
import { titles } from '../../../../core/tasks/list';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../../calm/Overview';
import { useLiveReload } from '../../../hooks/useLiveReload';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { TITLES_MS } from '../AttentionGroup';
import { AgentItem, type AgentItemProps } from './AgentItem';

/** The page of every open main agent of a person. */
export const personPath = (org: string, owner: string): string =>
  `/o/${encodeURIComponent(org)}/people/${encodeURIComponent(owner)}`;

export interface AgentsProps {
  readonly org: string;
  readonly owner: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
}

export interface AgentsRead {
  /** The loaded agents the user may read, one item per row. */
  readonly items: readonly AgentItemProps[];
  /** The task rows behind them. */
  readonly rows: readonly TaskRow[];
  readonly list: Agents;
  /** Reads the next page, or the first one again (`more` false). */
  readonly load: (more: boolean) => void;
}

/** The open main agents of `owner`, `limit` per page, kept current: after a reconnect `refresh` is read again. */
export function useAgents(
  { org, owner, state, userId, directory, now }: AgentsProps,
  limit: number,
  refresh: Refresh,
): AgentsRead {
  const { app } = useAppEnv();
  const list = useStore((store) => agentList(store.mainAgents, org, owner), app.store);
  const select = useMemo(() => selectAgentIds(org, owner), [org, owner]);
  const ids = useStore(select, app.store);
  const selectRows = useMemo(() => selectTaskRows(ids), [ids]);
  const rows = useStore(selectRows, app.store);
  useEffect(() => {
    if (rows.length === 0) return;
    const timer = setTimeout(() => void titles(app.tasks, rows), TITLES_MS);
    return () => clearTimeout(timer);
  }, [app, rows]);
  useEffect(() => {
    void loadMainAgents(app.tasks, org, owner, limit);
  }, [app, org, owner, limit]);
  useLiveReload(app.store, () => void loadMainAgents(app.tasks, org, owner, limit, false, refresh));
  const load = useCallback(
    (more: boolean) => void loadMainAgents(app.tasks, org, owner, limit, more),
    [app, org, owner, limit],
  );
  const items = useMemo(
    () =>
      rows
        // a task of a workgroup the verified log does not let the user read is never shown (the hub does not send one)
        .filter((row) => state.canRead(userId, WG, row.wg_id))
        .map((row): AgentItemProps => ({ org, id: row.task_id, state, userId, directory, now })),
    [rows, org, state, userId, directory, now],
  );
  return { items, rows, list, load };
}

export const agentKey = (item: AgentItemProps): string => item.id;

/** One agent as a row of the preview and of the full list. */
export function AgentRow({ item }: RowProps<AgentItemProps>) {
  return <AgentItem {...item} />;
}

/** A failed read of the agents with "Try again" (the loaded rows stay). */
export function AgentsError({ code, onReload }: { readonly code: string; readonly onReload: () => void }) {
  const { t, error } = useI18n();
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-red-800" data-testid="agents.error">
      <span>{error(code).title}</span>
      <button type="button" className="min-h-11 underline" onClick={onReload} data-testid="agents.reload">
        {t('attention.reload')}
      </button>
    </div>
  );
}

/** What stands in place of the agents while there are none: "Loading …", or that the person has no open agent. */
export function AgentsWaiting({ status }: { readonly status: Agents['status'] }) {
  const { t } = useI18n();
  if (status === 'error') return null;
  return (
    <p className="text-sm text-gray-600" data-testid={status === 'ready' ? 'agents.empty' : 'agents.loading'}>
      {t(status === 'ready' ? 'mainagent.agents.empty' : 'mainagent.agents.loading')}
    </p>
  );
}

export interface AgentListProps extends AgentsProps {
  /** The shown name of the person (the list's label). */
  readonly person: string;
  /** The hub's number of the person's open main agents. */
  readonly total: number;
}

export function AgentList({ person, total, ...props }: AgentListProps) {
  const { t } = useI18n();
  // never more than its ten rows, whatever the person's own list left in the store
  const { items, list, load } = useAgents(props, OVERVIEW_LIMIT, 'first');
  return (
    <div className="flex flex-col gap-2 sm:pl-4" data-testid="agents.list" data-owner={props.owner}>
      {list.code !== null && <AgentsError code={list.code} onReload={() => load(false)} />}
      {items.length === 0 && <AgentsWaiting status={list.status} />}
      {items.length > 0 && (
        <Overview total={total} allTo={personPath(props.org, props.owner)} testId="agents.overview">
          <OverviewList
            items={items}
            getKey={agentKey}
            Row={AgentRow}
            label={t('mainagent.agents.label', { person })}
            limit={OVERVIEW_LIMIT}
            testId="agents.rows"
          />
        </Overview>
      )}
    </div>
  );
}
