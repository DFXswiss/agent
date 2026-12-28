// Every responsible person of the open pull requests older than 24 hours of a workgroup (calm pages C4,
// contracts/changes/PR-STALE-BY-PERSON.md): `/o/:org/w/:wg/pulls/people` (the default workgroup's former
// `/o/:org/pulls/people` leads here, ADR-1516 section 6), the sub-page "Show all {n}" of "By responsible person" on the
// landing page leads to. In the shared sub-page shell (`FullListPage`): the way back to the landing page, the heading
// with the workgroup's name, a search over the names, the order ("Most first", the hub's order and the default, or "By
// name") and every person of the hub's `stale_people` in the shared windowed list (list `pulls.people`), each with the
// hub's number and a link to the full list filtered to their pull requests older than 24 hours. The rows are the hub's
// as sent (the first page of the open list carries them): the client counts nothing. While the hub sends none (the
// feature `pulls_stale_by_person` off, an older hub) the page says that the breakdown is not available and leads back
// to the pull requests; only an empty `stale_people` (no pull request older than 24 hours) makes it say that no person
// has one.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { pullsOnePageOn } from '../../../core/work/features';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { LinkState, useLinks } from '../../pulls/LinkList';
import { useAppEnv } from '../../shell/context';
import { Unlocking } from '../../unlock/Unlocking';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type PullsScope, ScopeGate, useLocked } from './parts';
import { HubPeople } from './PullsHubLists';
import { PERSON_LINK, staleOf } from './StalePeople';

const MORE = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline';

/** The list as the hub orders, filters and counts it while the feature `pulls_one_page` is on (`HubPeople`, ADR-1516
 *  section 12), else the page of before. */
export function PullsPeopleScreen() {
  const { app } = useAppEnv();
  const List = useStore(pullsOnePageOn, app.store) ? HubPeople : People;
  return <ScopeGate>{(scope) => <List key={scope.wg} scope={scope} />}</ScopeGate>;
}

/** One person of the page: the hub's entry, the name the rows show and the way to their pull requests. */
interface PersonEntry {
  readonly person: string;
  readonly count: number;
  readonly name: string;
  readonly to: string;
}

function StalePersonRow({ item }: RowProps<PersonEntry>) {
  const { locale } = useI18n();
  return (
    <div
      className="flex min-w-0 items-center justify-between gap-4"
      data-testid="pulls.people.row"
      data-person={item.person}
    >
      <Link className={`${PERSON_LINK} min-w-0 [overflow-wrap:anywhere]`} to={item.to} data-testid="pulls.people.link">
        {item.name}
      </Link>
      <span className="shrink-0 tabular-nums" data-testid="pulls.people.number">
        {formatNumber(item.count, locale)}
      </span>
    </div>
  );
}

const keyOf = (entry: PersonEntry): string => entry.person;
const nameOf = (entry: PersonEntry): string => entry.name;

function People({ scope }: { readonly scope: PullsScope }) {
  const { t, locale } = useI18n();
  const { org, wg } = scope;
  const locked = useLocked(org, wg);
  const links = useLinks(org, wg, null, !locked);
  const { list } = links;
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const all = scope.path(wg, true);
  const entries = useMemo(
    () =>
      (list.stalePeople ?? []).map((entry): PersonEntry => ({
        ...entry,
        name: personName(t, directory, entry.person),
        to: staleOf(all, entry.person),
      })),
    [list.stalePeople, t, directory, all],
  );
  const sorts = useMemo(
    (): SortDef<PersonEntry>[] => [
      // the hub's order, the most first: a stable sort that compares nothing keeps it
      { id: 'count', label: t('pulls.people.sort.count'), compare: () => 0 },
      { id: 'name', label: t('pulls.people.sort.name'), compare: (a, b) => a.name.localeCompare(b.name, locale) },
    ],
    [t, locale],
  );
  return (
    <FullListPage<PersonEntry>
      title={t('pulls.people.title', { wg: scope.wgName(wg) })}
      back={{ to: scope.path(wg), label: t('pulls.all.back') }}
      searchLabel={t('pulls.people.search')}
      searchPlaceholder={t('pulls.people.search')}
      sorts={sorts}
      listId="pulls.people"
      items={entries}
      getKey={keyOf}
      Row={StalePersonRow}
      text={nameOf}
      ready={!locked && (list.status === 'ready' || entries.length > 0)}
      empty={
        locked ? (
          <Unlocking org={org} wg={wg} />
        ) : list.status === 'ready' && list.stalePeople === undefined ? (
          // the hub sent no breakdown (the feature off, an older hub): nothing is known about the persons, so the page
          // says so and states no number - never "no person" (CONTRIBUTING "The frontend shows what the database holds")
          <p className="flex flex-col gap-1 text-sm text-gray-600" data-testid="pulls.people.unavailable">
            <span>{t('pulls.people.unavailable')}</span>
            <Link className={MORE} to={scope.path(wg)} data-testid="pulls.people.unavailable.back">
              {t('pulls.people.unavailable.back')}
            </Link>
          </p>
        ) : list.status === 'ready' ? (
          <p className="text-sm text-gray-600" data-testid="pulls.people.empty">
            {t('pulls.people.empty')}
          </p>
        ) : (
          <LinkState links={links} empty={t('pulls.empty')} />
        )
      }
      testId="pulls.people"
    />
  );
}
