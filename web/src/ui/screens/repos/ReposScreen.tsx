// The repository overview of an organization (ADR-1035 section 7 as ADR-1137 section 9 keeps it): the landing page
// `/o/:org/repos` in the DFX Work design (the prototype's `reposPage`) - the notes of a red develop or staging (it
// blocks every merge there) and of a reader that does not read, the search card, two ring tiles (the blocked
// repositories and the superseded pull requests, which no column shows; each filters the table), the card table with
// one row per core repository (CI of develop / staging / main as rings, open, ready to merge, red CI, conflicts,
// drafts, open issues, the age of the read or the reader's state) and the total row with the hub's totals (the one
// place of the column totals: no figure repeats them), at most ten rows - no more are read - with "Show all {n}" to
// `/o/:org/repos/all`, and that list page with every repository. The tile (`?show=`) stands in the address and goes
// with that link; the hub filters and orders. The search opens the list page with its text (`#q=`) on Enter: the hub
// takes no text, and a search among the first ten would look like one of all. The page reads
// `GET /v1/orgs/{org}/pulls/summary` (ADR-1137 section 7) and again on every frame `pulls` of the org (`useSummary`).
// It shows the hub's figures as they are and computes none (owner rule 2026-12-10); the open pull requests the user
// ignores are left out by the hub, the page names how many.
import '../../../core/i18n/lazy/measuring';
import '../../../core/i18n/lazy/repos';
import { type FormEvent, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { addressWith, SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import {
  type RepoRow,
  type RepoShow,
  type RepoSort,
  type RepoSortName,
  type RepoSummary,
  SHOWS,
} from '../../../core/repos/overview';
import { Card } from '../../calm/Card';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { ResponsiveTable, type TableSort } from '../../calm/ResponsiveTable';
import { useQueryParam } from '../../calm/useQuery';
import { nextSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { BUTTON } from '../members/ActionDialog';
import { type SummaryStatus, useSummary } from './hooks';
import {
  BlockedNote,
  Branches,
  measuringPath,
  ReaderNote,
  ReadState,
  repoLabel,
  repoPath,
  SHOW_KEY,
  Status,
  useColumns,
  useTotalFooter,
} from './parts';

const FIELD = 'min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 bg-white px-3 text-sm md:min-h-10';
const FIELD_LABEL = 'flex min-w-0 flex-col gap-1 text-xs font-medium text-gray-600';
const QUIET =
  'inline-flex min-h-11 items-center rounded-lg px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';
const TILE_BUTTON =
  'after:absolute after:inset-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const MORE_LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8';

/** The orders of the hub by the columns of the table that order it. */
const SORT_OF: Readonly<Record<string, RepoSortName>> = {
  repo: 'name',
  open: 'open',
  ready: 'merge_ready',
  red: 'red',
  conflict: 'conflict',
  draft: 'draft',
  issues: 'open_issues',
};

/** The hub's order for the chosen one of the table, undefined for the order the repositories were listed in. */
function sortOf(sort: TableSort | undefined): RepoSort | undefined {
  const name = sort === undefined ? undefined : SORT_OF[sort.column];
  return name === undefined ? undefined : `${name}_${sort!.direction}`;
}

/** What the address names to show alone, undefined for every repository. */
const showOf = (value: string): RepoShow | undefined => SHOWS.find((found) => found === value);

/** The note of the open pull requests the user ignores (left out of every figure, ADR-1035 amendment 1). */
function IgnoredNote({ count }: { readonly count: number }) {
  const { t, locale } = useI18n();
  if (count === 0) return null;
  return (
    <p className="text-sm text-gray-700" data-testid="repos.ignored">
      {count === 1 ? t('repos.ignored.one') : t('repos.ignored', { count: formatNumber(count, locale) })}
    </p>
  );
}

/** The search card, the ring tiles and the card table of the repositories (the prototype's `reposPage`). */
function Repositories({
  org,
  summary,
  show,
  sort,
  onSort,
}: {
  readonly org: string;
  readonly summary: RepoSummary;
  /** The filter the repositories of `summary` are of. */
  readonly show: RepoShow | undefined;
  readonly sort: TableSort | undefined;
  readonly onSort: (next: TableSort) => void;
}) {
  const { t, locale } = useI18n();
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  const [showing, setTile] = useQueryParam(SHOW_KEY);
  const tile = showOf(showing) ?? null;
  const columns = useColumns(org);
  const footer = useTotalFooter(summary);
  const all = addressWith(`${repoPath(org)}/all`, { [SHOW_KEY]: tile });
  // the landing page reads with a `limit`: such an answer always names the number
  const total = summary.total!;
  // the number belongs to the filter it was read for: until the chosen one is answered the link names none
  const counted = show === (tile ?? undefined);
  const search = (event: FormEvent) => {
    event.preventDefault();
    navigate(addressWith(all, { [SEARCH_KEY]: query.trim() }));
  };
  const press = (id: RepoShow, value: number) => (
    <button
      type="button"
      className={TILE_BUTTON}
      aria-pressed={tile === id}
      onClick={() => setTile(tile === id ? null : id)}
      data-testid={`repos.filter.${id}`}
    >
      {formatNumber(value, locale)}
    </button>
  );
  // the summary: what the table does not show - the repositories whose red develop or staging blocks every merge and
  // the superseded pull requests, both as the hub counted them (the totals of the columns stand in the total row)
  const figures: Figure[] = [
    {
      id: 'blocked',
      label: t('repos.figure.blocked'),
      ring: 'bad',
      value: press('blocked', summary.blocked),
      ...(summary.blocked > 0 && { tone: 'bad' as const }),
    },
    {
      id: 'superseded',
      label: t('repos.figure.superseded'),
      ring: 'warn',
      value: press('superseded', summary.totals.superseded),
    },
  ];
  return (
    <>
      <Card testId="repos.filters">
        <form role="search" className="flex min-w-0 flex-wrap items-end gap-4 p-4" onSubmit={search}>
          <label className={`${FIELD_LABEL} basis-80 grow`}>
            {t('repos.all.search')}
            <input
              type="search"
              className={FIELD}
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              data-testid="repos.filter.search"
            />
          </label>
        </form>
      </Card>
      <Card
        title={t('repos.title')}
        tools={
          tile === null ? undefined : (
            <button type="button" className={QUIET} onClick={() => setTile(null)} data-testid="repos.filter.clear">
              {t('repos.open.clear')}
            </button>
          )
        }
        testId="repos.tiles"
      >
        <div className="px-4 pb-4">
          <Overview figures={figures} testId="repos.overview" />
        </div>
      </Card>
      {/* no number beside the title: the rows are narrowed by the chosen tile, the hub's figures are the tiles'
          (rule E-58) */}
      <Card title={t('repos.title')} testId="repos.list">
        <div className="border-t border-gray-200">
          <ResponsiveTable<RepoRow>
            label={t('repos.title')}
            columns={columns}
            rows={summary.repos}
            getKey={(row) => row.id}
            limit={OVERVIEW_LIMIT}
            sort={sort}
            onSort={(id) => onSort(nextSort(columns, sort, id))}
            footer={footer}
            rowAttributes={(row) => ({ 'data-repo': row.id, 'data-blocked': String(row.blocked) })}
            empty={t('repos.open.none')}
            testId="repos.table"
          />
        </div>
        {total > OVERVIEW_LIMIT && (
          <div className="border-t border-gray-200 px-4 py-2">
            <Link
              className={MORE_LINK}
              to={all}
              data-testid="repos.overview.show-all"
              {...(counted && { 'data-total': total })}
            >
              {counted
                ? t('calm.overview.show-all', { count: formatNumber(total, locale) })
                : t('calm.overview.show-all.more')}
            </Link>
          </div>
        )}
      </Card>
    </>
  );
}

function Landing({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const [showing] = useQueryParam(SHOW_KEY);
  const [sort, setSort] = useState<TableSort>();
  const { status, reload } = useSummary(org, { show: showOf(showing), sort: sortOf(sort), limit: OVERVIEW_LIMIT });
  return (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('repos.title')} testId="repos.info">
              {t('repos.intro')}
            </Info>
          }
          title={t('repos.title')}
          testId="repos"
          tools={
            <>
              <Link className={BUTTON} to={measuringPath(org)} data-testid="repos.measuring.open">
                {t('measuring.title')}
              </Link>
              <Link className={BUTTON} to={`${repoPath(org)}/all`} data-testid="repos.all.open">
                {t('repos.all.open')}
              </Link>
            </>
          }
        />
      }
      testId="repos.screen"
    >
      <Status status={status} reload={reload} />
      {status.kind === 'ready' && (
        <>
          <ReaderNote reader={status.summary.reader} />
          <BlockedNote org={org} names={status.summary.blockedNames} total={status.summary.blocked} />
          <IgnoredNote count={status.summary.ignored} />
          {status.summary.total === 0 && !status.narrowed ? (
            <p className="text-sm text-gray-600" data-testid="repos.empty">
              {t('repos.empty')}
            </p>
          ) : (
            <Repositories org={org} summary={status.summary} show={status.show} sort={sort} onSort={setSort} />
          )}
        </>
      )}
    </Page>
  );
}

export function ReposScreen() {
  const { org } = useParams() as { readonly org: string };
  return <Landing org={org} />;
}

function RepoLine({ item }: RowProps<RepoRow & { readonly org: string }>) {
  const { t, locale } = useI18n();
  const count = (value: number) => formatNumber(value, locale);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 py-2" data-testid="repos.all.row">
      {item.repo === null ? (
        <span className="text-gray-700">{repoLabel(item)}</span>
      ) : (
        <Link className="text-blue-800 underline" to={repoPath(item.org, item.repo)}>
          {item.repo}
        </Link>
      )}
      <span className="text-sm text-gray-700">
        {t('repos.column.open')} {count(item.counts.open)} · {t('repos.column.conflict')} {count(item.counts.conflict)}{' '}
        · {t('repos.column.red')} {count(item.counts.red)}
      </span>
      <Branches row={item} named />
      <ReadState row={item} />
    </div>
  );
}

/** The orders of the list page after the hub's own one: the hub makes them too. */
const ALL_SORTS: Readonly<Record<string, RepoSort>> = { name: 'name_asc', open: 'open_desc' };

function All({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const [showing] = useQueryParam(SHOW_KEY);
  // every repository the filter holds: the hub's list of core repositories, which its one statement reads whole
  const show = showOf(showing);
  const [sortValue] = useQueryParam(SORT_KEY);
  const sort = Object.hasOwn(ALL_SORTS, sortValue) ? ALL_SORTS[sortValue] : undefined;
  const { status: read, reload } = useSummary(org, { show, sort });
  // the repositories and the number of one filter never stand under another one, nor the rows of one order
  const other = read.kind === 'ready' && (read.show !== show || read.sort !== sort);
  const status: SummaryStatus = other ? { kind: 'loading' } : read;
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: SHOW_KEY,
        label: t('repos.filter.show'),
        options: SHOWS.map((value) => ({ value, label: t(`repos.figure.${value}`) })),
      },
    ],
    [t],
  );
  // the hub orders the list, its own order first: the page keeps the rows as they come (KONZEPT E-101)
  const sorts = useMemo(
    (): readonly SortDef<RepoRow>[] => [
      { id: 'hub', label: t('repos.all.sort.hub'), compare: asGiven },
      { id: 'name', label: t('repos.all.sort.name'), compare: asGiven },
      { id: 'open', label: t('repos.all.sort.open'), compare: asGiven },
    ],
    [t],
  );
  const items = status.kind === 'ready' ? status.summary.repos.map((row) => ({ ...row, org })) : [];
  return (
    <FullListPage<RepoRow & { readonly org: string }>
      title={t('repos.all.title')}
      back={{ to: repoPath(org), label: t('repos.title') }}
      listId="repos.all"
      items={items}
      getKey={(item) => item.id}
      Row={RepoLine}
      text={(item) => repoLabel(item)}
      searchLabel={t('repos.all.search')}
      sorts={sorts}
      filters={filters}
      filteredByHub
      ready={status.kind === 'ready'}
      intro={
        // no note of the blocked ones here: each row names its red branch, and the filter shows them alone
        status.kind === 'ready' ? (
          <ReaderNote reader={status.summary.reader} />
        ) : (
          <Status status={status} reload={reload} />
        )
      }
      empty={
        status.kind === 'ready' ? (
          <p className="text-sm text-gray-600" data-testid="repos.empty">
            {t(show === undefined ? 'repos.empty' : 'repos.open.none')}
          </p>
        ) : null
      }
      testId="repos.all"
    />
  );
}

export function AllReposScreen() {
  const { org } = useParams() as { readonly org: string };
  return <All org={org} />;
}
