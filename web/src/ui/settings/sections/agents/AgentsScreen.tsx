// Every agent ever connected to the account, the list page `/settings/agents` below the page "Account" (06-web.md
// section 8.3): newest first, read page by page as the list is scrolled; `?state=live|ended` shows the orchestrators or
// the earlier agents alone, which the hub filters. A live agent has "Disconnect" in its row menu, as in the section.
import { useCallback, useMemo, useState } from 'react';
import { AGENT_HALVES } from '../../../../core/agents/list';
import '../../../../core/i18n/lazy/agents';
import { type AgentEntry, LIVE_STATES } from '../../../../core/store/slices/agents';
import type { FilterDef } from '../../../calm/FilterBar';
import { FullListPage } from '../../../calm/FullListPage';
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

const keyOf = (item: Item): string => item.entry.agentId;
const attributesOf = (item: Item) => agentAttributes(item.entry);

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
  const { t } = useI18n();
  const reason = useReason();
  const [state] = useQueryParam('state');
  const [turn, setTurn] = useState(0);
  const [target, setTarget] = useState<AgentEntry | null>(null);
  const list = useAgentPages(AGENT_HALVES.find((half) => half === state) ?? null, turn);
  const load = useCallback(() => setTurn((value) => value + 1), []);
  useFreshReload(app.store, load, PRESENCE_REFRESH_MS);
  const { rows } = list;
  const items = useMemo(() => (rows ?? []).map((entry): Item => ({ entry, onDisconnect: setTarget })), [rows]);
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
        {...(list.code !== null && {
          intro: (
            <div role="alert" className="flex flex-wrap items-center gap-2" data-testid="agents.load-failed">
              <span>{t('agents.load-failed', { reason: reason(list.code) })}</span>
              <button type="button" className="min-h-11 underline" onClick={load} data-testid="agents.retry">
                {t('agents.retry')}
              </button>
            </div>
          ),
        })}
        filters={filters}
        filteredByHub
        items={items}
        getKey={keyOf}
        Row={AgentRow}
        rowAttributes={attributesOf}
        ready={rows !== null}
        empty={
          rows === null ? (
            list.code === null && <p data-testid="agents.loading">{t('agents.loading')}</p>
          ) : (
            <p data-testid="agents.empty">{t('agents.empty')}</p>
          )
        }
        hasMore={list.paging.hasMore}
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
