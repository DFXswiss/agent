// Every agent ever connected to the account, the list page `/settings/agents` below the page "Account" (06-web.md
// section 8.3): newest first or, by the hub, oldest first (`useHubView`), read page by page as the list is scrolled;
// `?state=live|ended` shows the orchestrators or the earlier agents alone, which the hub filters. The order by name and
// the search over the name and the computer are made here, because the hub holds both only sealed (E-58, E-101). Both are
// of the whole list: until its last page is read the rows keep the hub's order, a search shows no result, and the page
// says so. A live agent has "Disconnect" in its row menu, as in the section.
import { useCallback, useMemo, useState } from 'react';
import { SEARCH_KEY, SORT_KEY } from '../../../../core/calm/query';
import { AGENT_HALVES } from '../../../../core/agents/list';
import '../../../../core/i18n/lazy/agents';
import { type AgentEntry, LIVE_STATES } from '../../../../core/store/slices/agents';
import type { FilterDef } from '../../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../../calm/orders';
import { useHubView } from '../../../calm/useHubView';
import { useQueryParam } from '../../../calm/useQuery';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { PRESENCE_REFRESH_MS } from '../../../screens/devices/presence';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { DisconnectDialog } from './Disconnect';
import {
  agentAttributes,
  AgentCreated,
  AgentMenu,
  AgentStateLabel,
  AgentTitle,
  AgentUsed,
  useAgentPages,
} from './rows';

interface Item {
  readonly entry: AgentEntry;
  readonly onDisconnect: (entry: AgentEntry) => void;
}

/** The order by name in the address. */
const NAME = 'name';

const NO_SORTS: readonly SortDef<Item>[] = [];

const keyOf = (item: Item): string => item.entry.agentId;
const attributesOf = (item: Item) => agentAttributes(item.entry);
/** An agent whose label does not open has no name to order by: it stands last, and no search finds it. */
const nameOf = (item: Item): string => item.entry.label?.name ?? '';
const textOf = ({ entry: { label } }: Item): string => (label === null ? '' : `${label.name} ${label.host}`);

function AgentRow({ item }: RowProps<Item>) {
  const { entry, onDisconnect } = item;
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 items-start gap-2">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <AgentTitle entry={entry} />
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-600">
          <AgentStateLabel entry={entry} />
          <span>
            {t('agents.col.used')}: <AgentUsed entry={entry} />
          </span>
          <span>
            {t('agents.col.created')}: <AgentCreated entry={entry} />
          </span>
        </div>
      </div>
      {LIVE_STATES.includes(entry.state) && <AgentMenu entry={entry} onDisconnect={onDisconnect} />}
    </div>
  );
}

export function AgentsScreen() {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  const [state] = useQueryParam('state');
  const [turn, setTurn] = useState(0);
  const [target, setTarget] = useState<AgentEntry | null>(null);
  const asked = useHubView<Item>();
  const list = useAgentPages(AGENT_HALVES.find((half) => half === state) ?? null, turn, undefined, asked);
  const load = useCallback(() => setTurn((value) => value + 1), []);
  useFreshReload(app.store, load, PRESENCE_REFRESH_MS);
  const { rows } = list;
  const items = useMemo(() => (rows ?? []).map((entry): Item => ({ entry, onDisconnect: setTarget })), [rows]);
  const { hasMore } = list.paging;
  const searching = useQueryParam(SEARCH_KEY)[0].trim() !== '';
  const named = useQueryParam(SORT_KEY)[0] === NAME;
  /** The order by name or the search waits for the rest of the list. */
  const unread = hasMore && (searching || named);
  const byHub = asked.controls.sorts;
  const sorts = useMemo(
    (): readonly SortDef<Item>[] => [
      // a hub that knows no order gives the newest first
      ...(byHub ?? [{ id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven }]),
      { id: NAME, label: t('calm.list.sort.name'), compare: hasMore ? asGiven : byText(nameOf, locale) },
    ],
    [byHub, t, locale, hasMore],
  );
  // the order by name is made here, of the whole list; the hub makes the others, page by page
  useWholeList(NO_SORTS, list.paging, searching || named);
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: 'state',
        label: t('agents.col.state'),
        options: [
          { value: 'live', label: t('agents.main.title') },
          { value: 'ended', label: t('agents.history.title') },
        ],
      },
    ],
    [t],
  );
  return (
    <>
      <FullListPage<Item>
        listId="settings.agents"
        title={t('agents.title')}
        back={{ to: '/settings', label: t('shell.page.account-title') }}
        {...((list.code !== null || unread) && {
          intro: (
            <>
              {/* a failed read does not make the list whole: why the order or the search does not apply stays said */}
              {unread && (
                <p role="status" className="text-sm text-gray-600" data-testid="agents.all.reading">
                  {t('agents.all.reading')}
                </p>
              )}
              {list.code !== null && (
                <div role="alert" className="flex flex-wrap items-center gap-2" data-testid="agents.load-failed">
                  <span>{t('agents.load-failed', { reason: reason(list.code) })}</span>
                  <button type="button" className="min-h-11 underline" onClick={load} data-testid="agents.retry">
                    {t('agents.retry')}
                  </button>
                </div>
              )}
            </>
          ),
        })}
        filters={filters}
        filteredByHub
        searchLabel={t('agents.all.search')}
        searchPlaceholder={t('agents.all.search')}
        text={textOf}
        sorts={sorts}
        sortStays
        items={items}
        getKey={keyOf}
        Row={AgentRow}
        rowAttributes={attributesOf}
        // the search says nothing of a list that is not whole: neither a result nor that there is none
        ready={rows !== null && !(searching && hasMore)}
        empty={
          rows === null ? (
            list.code === null && <p data-testid="agents.loading">{t('agents.loading')}</p>
          ) : searching && hasMore ? null : (
            <p data-testid="agents.empty">{t('agents.empty')}</p>
          )
        }
        hasMore={hasMore}
        loading={list.paging.loading}
        failed={list.paging.failed}
        onLoadMore={list.paging.loadMore}
        testId="agents.all"
      />
      {target !== null && (
        <DisconnectDialog target={target} liveHeld={list.liveHeld} onClose={() => setTarget(null)} onDone={load} />
      )}
    </>
  );
}
