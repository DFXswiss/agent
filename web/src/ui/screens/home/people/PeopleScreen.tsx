// Every person with open main agents (the sub-page `/o/:org/people`, right `org:member`; 06-web.md section 4.0a,
// calm pages ADR-796 C4): the full list the start page shows the first ten rows of ("By person"), in the sub-page
// shell – the way back to the start page by person (to the tasks while the start page of net free is on, ADR-1189,
// `useSituationBack`), a search over the names (sealed, so the browser searches the
// loaded rows; `#q=`), the order (the user first and the others by name, or the people with the most open agents
// first; `?sort=`) and the shared windowed list (`home.people`). Both orders are the browser's, so the page reads the
// hub's pages one after the other and keeps the hub's order until the last one (`calm/orders.ts`). A row is the row of
// the start page (`PersonRow`): it opens the person's agents. While the start page of net free is on its introduction
// leads to the other organizations with open tasks, which the start page's view by person named (`PeopleElsewhere`).
import '../../../../core/i18n/lazy/home';
import { useCallback, useMemo } from 'react';
import { useParams } from 'react-router-dom';
import { loadPeople } from '../../../../core/agents/people';
import { STEP, WINDOW } from '../../../../core/attention/view';
import type { OrgState } from '../../../../core/log/state';
import type { Directory } from '../../../../core/tasks/directory';
import { startNetFreeOn } from '../../../../core/work/features';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { ofWhole, useWholeList } from '../../../calm/orders';
import { useNow } from '../../../countdown/useNow';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { useDirectory, useOrgView } from '../../tasks/hooks';
import { useSituationBack } from '../hooks';
import { BY_PERSON, ElsewhereLink } from '../Elsewhere';
import { useAcross } from '../Overview';
import { PeopleError, PeopleWaiting, PersonRow, type PersonRowProps, usePeople } from './PeopleView';
import '../../../../core/i18n/lazy/mainagent';

/** One person of the full list: the row's content and its place in the page's order. */
interface Entry extends PersonRowProps {
  readonly place: number;
}

function EntryRow({ item }: RowProps<Entry>) {
  return <PersonRow {...item} />;
}

const entryKey = (entry: Entry): string => entry.person.owner_id;
const entryName = (entry: Entry): string => entry.name;
/** The page's order: the user first, the others by name. */
const byPlace = ofWhole((a: Entry, b: Entry): number => a.place - b.place);
/** The people with the most open main agents first (the hub's number), equal ones in the page's order. */
const byAgents = ofWhole((a: Entry, b: Entry): number => b.person.agents - a.person.agents || byPlace(a, b));

/** The way to the other organizations with open tasks (`ElsewhereLink`, with the counters of `useAcross`), where each
 *  stands with the hub's number (`open_total`) as a link to this sub-page there. */
function PeopleElsewhere({ org }: { readonly org: string }) {
  const across = useAcross();
  return <ElsewhereLink org={org} across={across} of={BY_PERSON} />;
}

function People(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
}) {
  const { org, state, userId, directory } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const now = useNow(true, 30_000);
  const { people, order, nameOf } = usePeople(org, userId, directory);
  const back = useSituationBack(org);
  const netFree = useStore(startNetFreeOn, app.store);
  // in the hub's order, each with its place in the page's one
  const items = useMemo((): readonly Entry[] => {
    const places = new Map(order.map((owner, place) => [owner, place]));
    return people.owners.map((owner) => ({
      org,
      person: people.rows[owner]!,
      name: nameOf(owner),
      state,
      userId,
      directory,
      now,
      place: places.get(owner)!,
    }));
  }, [order, people.owners, people.rows, nameOf, org, state, userId, directory, now]);
  const sorts = useMemo(
    (): SortDef<Entry>[] => [
      { id: 'name', label: t('mainagent.people.sort.name'), compare: byPlace },
      { id: 'agents', label: t('mainagent.people.sort.agents'), compare: byAgents },
    ],
    [t],
  );
  const loadMore = useCallback(() => void loadPeople(app.tasks, org, true), [app, org]);
  const paging = {
    hasMore: people.nextAfter !== null,
    loading: people.status === 'loading',
    failed: people.code !== null,
    loadMore,
  };
  // neither order is the hub's, also not the one the page opens with
  useWholeList(sorts, paging, true);
  return (
    <FullListPage<Entry>
      title={t('mainagent.people.title')}
      back={back}
      testId="home.people"
      searchLabel={t('mainagent.people.search')}
      // the other organizations with open tasks, which the start page named beside its view by person: here while the
      // start page of net free is on (ADR-1189), whose page names them nowhere; and a failed read is said above the
      // list: the loaded rows stay, "Try again" reads the page again
      {...((netFree || people.code !== null) && {
        intro: (
          <>
            {netFree && <PeopleElsewhere org={org} />}
            {/* a failed first read is read again itself, also over rows an earlier visit left (`loadPeople`) */}
            {people.code !== null && <PeopleError org={org} code={people.code} />}
          </>
        ),
      })}
      listId="home.people"
      items={items}
      getKey={entryKey}
      Row={EntryRow}
      text={entryName}
      sorts={sorts}
      // until the first page is read the page says so instead of counting people it does not know
      ready={order.length > 0 || people.status === 'ready'}
      empty={<PeopleWaiting status={people.status} rows={order.length} />}
      // a person's row may hold its opened agents: at most `WINDOW` rows in the DOM, moved by `STEP` (HOT-05)
      page={STEP}
      maxRows={WINDOW}
      // while the hub has a further page the shell states no number of entries: the loaded rows are not every person
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={loadMore}
    />
  );
}

export function HomePeopleScreen() {
  const { org } = useParams() as { readonly org: string };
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
  return <People org={org} state={state} userId={userId} directory={directory} />;
}
