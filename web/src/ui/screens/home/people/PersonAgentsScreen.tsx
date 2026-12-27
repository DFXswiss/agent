// Every open main agent of one person (the sub-page `/o/:org/people/:person`, right `org:member`; 06-web.md section
// 4.0a, calm pages ADR-796 C4): the full list whose first ten rows the person's opened row shows (`AgentList.tsx`), in
// the sub-page shell with the way back to every person and the shared windowed list (`home.people.agents`), newest
// activity first (the hub's order), which reads the hub's next page as it is scrolled. The titles are sealed and pulled
// for the loaded rows alone, so the page offers no search over a list it does not know as a whole.
import '../../../../core/i18n/lazy/home';
import '../../../../core/i18n/lazy/mainagent';
import { useParams } from 'react-router-dom';
import { PAGE_SIZE } from '../../../../core/agents/people';
import { WINDOW } from '../../../../core/attention/view';
import { FullListPage } from '../../../calm/FullListPage';
import { useNow } from '../../../countdown/useNow';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useIdentities } from '../../../settings/sections/github/identities';
import { useDirectory, useOrgView } from '../../tasks/hooks';
import type { AgentItemProps } from './AgentItem';
import { agentKey, AgentRow, AgentsError, type AgentsProps, AgentsWaiting, useAgents } from './AgentList';

function PersonAgents(props: Omit<AgentsProps, 'now'>) {
  const { org, owner, userId, directory } = props;
  const { t } = useI18n();
  const now = useNow(true, 30_000);
  // the GitHub identities the agents act as are named from the user's identity records
  useIdentities();
  const { items, list, load } = useAgents({ ...props, now }, PAGE_SIZE);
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
        intro: <AgentsError code={list.code} onReload={() => load(items.length > 0)} />,
      })}
      listId="home.people.agents"
      items={items}
      getKey={agentKey}
      Row={AgentRow}
      ready={items.length > 0 || list.status === 'ready'}
      empty={<AgentsWaiting status={list.status} />}
      page={PAGE_SIZE}
      maxRows={2 * WINDOW}
      hasMore={list.nextBefore !== null}
      loading={list.status === 'loading'}
      failed={list.code !== null}
      onLoadMore={() => load(true)}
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
