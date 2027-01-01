// Every open pull request of the repositories of the organization's overview setting on a page of its own (ADR-1516
// section 12): `/o/:org/pulls/open`, of one kind with `?kind=feature` or `?kind=release`, the list the page "Pull
// Requests" leads to. In the shared shell (`FullListPage`): the way back, the heading, the search over the
// repository, the number, the title and the author, the filters and orders of the hub, and every row (`OpenRow`).
//
// - The filters come with the link of a figure of the one page: the person (`person`) and the age (`age`), and the
//   list's own (`OPEN_FILTER_KEYS`). This page has no defaults: a filter the address does not name is "All".
// - With a person chosen the list holds the pull requests whose responsible task lies in one workgroup, the one the
//   address names (`wg`, the default workgroup without it): the page names it and leads to the others
//   (`PersonWorkgroup`). A workgroup of the address goes out only once the organization's log confirms it: until then
//   nothing is read, and for one that is not found the page says so and reads nothing. Without a person it holds every
//   counted repository.
// - The list of the release pull requests holds the entry of the production release (`ReleaseCard`) for a person who may
//   release: it acts on these pull requests.
// - The hub filters, orders and counts. The one number of the page is the total the hub stored for exactly these
//   filters; where it stores none (`total` null) the page shows no number, and it never counts its rows. The list reads
//   its next page of 50 while scrolling, and only that one; every other read of the page (a live frame `pulls`,
//   "Reload", the fallback) reads the pages asked for again, one after the other (`readOpenAll`), at most `MAX_PAGES`;
//   beyond them the page says that it shows a part.
// - The search takes the rows that are read and reads on while none matches (`WindowedList`): the hub has no search.
import '../../../core/i18n/lazy/pulls';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { pullsAgeFilterActive } from '../../../core/work/features';
import {
  KINDS,
  OPEN_ALL_PAGE,
  type OpenAllPull,
  openAllQuery,
  type OpenPages,
  readOpenAll,
  SORTS,
} from '../../../core/repos/openAll';
import type { TasksContext } from '../../../core/tasks/pull';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { ReadState } from '../../calm/ReadState';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ReleaseCard } from '../../release/ReleaseCard';
import { useAppEnv } from '../../shell/context';
import { usePullsScope } from '../pulls/parts';
import { AgeFilter } from './age';
import { EVERY_KEYS, Head, KIND_KEY, OPEN_FILTER_KEYS, OpenRow, queryOf, useEveryFilters } from './EveryOpenPull';
import { useAgeChoice, useNamedChoices, usePersonChoice, useWgChoice } from './filters';
import { FormerLists } from './FormerLists';
import { onePageAddress } from './onePage';
import { useOrgRead, usePersonFilter, withPerson } from './OpenPullsScreen';
import { PersonWorkgroup } from './PersonWorkgroup';

/** The most pages the list loads (2,000 pull requests): beyond them the page says that it shows a part. */
export const MAX_PAGES = 40;

/** What the search matches (module comment). */
const searchText = (item: OpenAllPull): string => `${item.repo}#${item.number} ${item.title} ${item.author}`;

/** The entry of the one-step production release for a person who may release in the workgroup the address names, on the
 *  list of the release pull requests alone, also while none is open. */
function Release({ org, wg }: { readonly org: string; readonly wg: string }) {
  const found = usePullsScope(wg);
  return found.kind === 'ready' ? <ReleaseCard org={org} wg={found.scope.wg} /> : null;
}

export function EveryOpenScreen() {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const { org } = useParams() as { readonly org: string };
  const [kindValue, setKind] = useQueryParam(KIND_KEY);
  const kind = KINDS.find((id) => id === kindValue) ?? 'all';
  // `all` in a typed address is no choice of the filter "Kind" but no filter: the address loses it, so no chip names it
  const noKind = kindValue === 'all';
  useEffect(() => {
    if (noKind) setKind(null, 'effect');
  }, [noKind, setKind]);
  const release = kind === 'release';
  const { person, ready } = usePersonChoice();
  const { age } = useAgeChoice();
  const aged = useStore(pullsAgeFilterActive, app.store);
  const wg = useWgChoice();
  const named = useNamedChoices();
  // without a person the list depends on no workgroup and names none
  const found = usePullsScope(named.wg);
  const confirmed = person === null || wg === null || found.kind === 'ready';
  const missing = !confirmed && found.kind === 'not-found';
  const { values } = useUrlFilters(OPEN_FILTER_KEYS);
  const [sortValue] = useQueryParam(SORT_KEY);
  const sort = SORTS.find((id) => id === sortValue) ?? SORTS[0];
  const query = useMemo(
    () => queryOf(values, sort, person, kind, aged ? { age } : undefined, wg),
    [values, sort, person, kind, aged, age, wg],
  );
  const search = openAllQuery(query, null).toString();
  const [paging, setPaging] = useState({ search, pages: 1 });
  // a new filter or order starts again at one page
  const pages = paging.search === search ? paging.pages : 1;
  const load = useCallback(
    (tasks: TasksContext, held: OpenPages | null) => readOpenAll(tasks, org, query, pages, held),
    [org, query, pages],
  );
  // a further page keeps the rows on screen and is read alone
  const read = useOrgRead<OpenPages>(org, `open-all\n${search}`, ready && confirmed ? load : null, (held) => {
    return held.next !== null && held.pages < pages;
  });
  const { further } = read;
  const asked = useRef({ search, pages });
  useEffect(() => {
    const before = asked.current;
    asked.current = { search, pages };
    if (before.search === search && before.pages !== pages) further();
  }, [search, pages, further]);
  const answer = read.answer;
  const next = answer !== null && answer.next !== null;
  const short = next && answer.pages < pages;
  const failed = short && read.error !== null;
  const loading = short && !failed;
  const more = next && (pages < MAX_PAGES || short);
  const capped = next && !more;
  const personFilter = usePersonFilter(org);
  const own = useEveryFilters(org, person, !aged, values[EVERY_KEYS.state]);
  const filters = useMemo(() => [personFilter, ...own], [personFilter, own]);
  const sorts = useMemo(
    // the hub orders the list: a stable sort that compares nothing keeps its order
    () => SORTS.map((id): SortDef<OpenAllPull> => ({ id, label: t(`pulls.every.sort.${id}`), compare: () => 0 })),
    [t],
  );
  const title = t(`pulls.every.${kind}.title`);
  return (
    <FullListPage<OpenAllPull>
      title={title}
      info={
        <Info topic={title} testId="pulls.open.info">
          {release ? t('pulls.every.release.intro') : t('pulls.every.info')}
        </Info>
      }
      back={{
        to: onePageAddress(org, wg, withPerson('', named.person, named.age), '', 'open'),
        label: t('pulls.all.back'),
      }}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      filters={filters}
      // the hub's stored total is the one number of the page
      uncounted
      sorts={sorts}
      intro={
        <>
          {release && <Release org={org} wg={named.wg} />}
          {person !== null && <PersonWorkgroup wg={named.wg} />}
          <AgeFilter />
          <FormerLists />
          {answer !== null && answer.total !== null && (
            <p className="text-sm text-gray-700" data-testid="pulls.open.total" data-total={answer.total}>
              {t(answer.total === 1 ? 'pulls.every.total.one' : 'pulls.every.total', {
                count: formatNumber(answer.total, locale),
              })}
            </p>
          )}
          {answer !== null && answer.uncounted > 0 && (
            <p className="text-sm text-yellow-800" data-testid="pulls.open.uncounted">
              {t('pulls.every.uncounted', { count: formatNumber(answer.uncounted, locale) })}
            </p>
          )}
          {capped && (
            <p className="text-sm text-gray-600" data-testid="pulls.open.capped">
              {/* the page's own limit, not a number of its rows */}
              {t('pulls.every.capped', { count: formatNumber(MAX_PAGES * OPEN_ALL_PAGE, locale) })}
            </p>
          )}
        </>
      }
      listId={release ? 'open-pulls.every.release' : 'open-pulls.every'}
      items={answer?.pulls ?? []}
      // the age filter stands outside the shell; the hub's total stays in the introduction
      narrowedBy={age ?? ''}
      getKey={(item) => item.id}
      Row={OpenRow}
      tableHead={<Head />}
      rowAttributes={(item) => ({ 'data-number': item.number, 'data-repo': item.repo, 'data-state': item.state })}
      text={searchText}
      // a row of four columns with its blockers and times is heavy: a window of 100, as the workgroup's list
      maxRows={100}
      ready={answer !== null}
      hasMore={next}
      loading={loading}
      failed={failed}
      {...(more && {
        // the list never asks while a page is read (`WindowedList`)
        onLoadMore: () => {
          if (failed) further();
          else setPaging({ search, pages: pages + 1 });
        },
      })}
      empty={
        missing ? (
          <p className="px-4 py-3 text-sm text-gray-600" data-testid="pulls.not-found">
            {t('pulls.not-found')}
          </p>
        ) : answer === null ? (
          <ReadState read={read} failed="repos.open.failed" loading="repos.open.loading" testId="pulls.open" />
        ) : (
          <p className="px-4 py-3 text-sm text-gray-600" data-testid="pulls.open.empty">
            {t(release ? 'pulls.every.release.empty' : 'pulls.every.empty')}
          </p>
        )
      }
      testId="pulls.open"
    />
  );
}
