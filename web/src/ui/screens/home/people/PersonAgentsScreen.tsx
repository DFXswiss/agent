// Every open main agent of one person (the sub-page `/o/:org/people/:person`, right `org:member`; 06-web.md section
// 4.0a, calm pages ADR-796 C4): the full list whose first ten rows the person's opened row shows (`AgentList.tsx`), in
// the sub-page shell with the way back to every person and the shared windowed list (`home.people.agents`), newest
// activity first (the hub's order), which reads the hub's next page as it is scrolled. The titles are sealed, so the
// browser searches those of the loaded rows and reads on while none matches; the order by title reads the whole list.
import '../../../../core/i18n/lazy/home';
import '../../../../core/i18n/lazy/mainagent';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { PAGE_SIZE } from '../../../../core/agents/people';
import { STEP, WINDOW } from '../../../../core/attention/view';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../../calm/orders';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useIdentities } from '../../../settings/sections/github/identities';
import { useDirectory, useOrgView, useRowInfo } from '../../tasks/hooks';
import { titleText } from '../AttentionGroup';
import type { AgentItemProps } from './AgentItem';
import { agentKey, AgentRow, AgentsError, type AgentsProps, AgentsWaiting, useAgents } from './AgentList';

function PersonAgents(props: Omit<AgentsProps, 'now'>) {
  const { org, owner, userId, directory } = props;
  const { t, locale } = useI18n();
  const now = useNow(true, 30_000);
  // the GitHub identities the agents act as are named from the user's identity records
  useIdentities();
  const { items, rows, list, load } = useAgents({ ...props, now }, PAGE_SIZE, 'held');
  const info = useRowInfo(rows);
  const text = useCallback((item: AgentItemProps) => titleText(info.get(item.id)?.title), [info]);
  const sorts = useMemo<readonly SortDef<AgentItemProps>[]>(
    () => [
      { id: 'active', label: t('mainagent.agents.sort.active'), compare: asGiven },
      { id: 'title', label: t('attention.sort.title'), compare: byText(text, locale) },
    ],
    [t, text, locale],
  );
  const loadMore = useCallback(() => load(true), [load]);
  const further = {
    hasMore: list.nextBefore !== null,
    loading: list.status === 'loading',
    failed: list.code !== null,
    loadMore,
  };
  useWholeList(sorts, further);
  return (
    <FullListPage<AgentItemProps>
      title={
        owner === userId
          ? t('mainagent.agents.mine')
          : t('mainagent.agents.label', { person: personName(t, directory, owner) })
      }
      back={{ to: `/o/${encodeURIComponent(org)}/people`, label: t('mainagent.people.title') }}
      testId="home.person"
      {...(list.code !== null && {
        // without a further page the first read failed, over rows an earlier visit left
        intro: <AgentsError code={list.code} onReload={() => load(items.length > 0 && list.nextBefore !== null)} />,
      })}
      listId="home.people.agents"
      items={items}
      getKey={agentKey}
      Row={AgentRow}
      text={text}
      searchLabel={t('attention.search')}
      searchPlaceholder={t('attention.search')}
      sorts={sorts}
      ready={items.length > 0 || list.status === 'ready'}
      empty={<AgentsWaiting status={list.status} />}
      // as on the page of every person: `WINDOW` rows, moved by `STEP`. A move never drops a row near the view, so the
      // window grows by a step on a tall screen (`WindowedList`); a step of a whole page of the hub made it 150 rows
      page={STEP}
      maxRows={WINDOW}
      hasMore={further.hasMore}
      loading={further.loading}
      failed={further.failed}
      onLoadMore={loadMore}
    />
  );
}

export function HomePersonScreen() {
  const { org, person } = useParams() as { readonly org: string; readonly person: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const loading = (
    <p className="p-4" data-testid="home.loading">
      {t('home.loading')}
    </p>
  );
  // two checks (KOR-32): each condition on its own
  if (state === null) return loading;
  if (userId === null) return loading;
  return <PersonAgents key={person} org={org} owner={person} state={state} userId={userId} directory={directory} />;
}
