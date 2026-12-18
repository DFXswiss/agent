// The open pull request overview of an organization (ADR-1516 as the owner's decision of 2026-12-18 on release #1560
// amends its section 4): a calm page like every other, without an exception to C2, C3, C14 or E-61.
//
// - The landing page `/o/:org/open-pulls` in the DFX Work design (`Landing`): its head, the search card, its summary
//   (C14) as ring tiles: the open pull requests of the repositories the hub holds a count of, and the repositories
//   without a current count, both as the hub computes them (E-58). Below it the first ten rows of the card table
//   "Repository" / "Open" in the setting's order (C3) and "Show all {n}" to the sub-page when the setting names more.
//   The prototype's repositories table also has the states of develop, staging and main, "Ready", "Red CI", "Issues"
//   and "Read": the hub's answer of this page holds none of them, so the table has none.
// - The sub-page `/o/:org/open-pulls/all` is the one place of the whole table (C4): every repository of the setting in
//   the shared sub-page shell, with its search.
//
// The rows are the repositories of the organization's setting (`/o/:org/settings/pull-overview`) as the hub answers
// them (`GET /v1/orgs/{org}/pulls/open-counts`, read with every visit and again on every live frame `pulls` of the org);
// a count the hub does not hold shows a dash, never a zero. The count is GitHub's open pull requests of the repository -
// drafts, every author and base, release pull requests and ignored ones -, a figure of its own beside the count "Open"
// of the repositories page, which counts only feature branches into the counting base; neither page shows the other's.
// The page computes nothing and keeps nothing across loads (owner rule 2026-12-10). Before the first answer it says
// that it reads; after a failed read it shows the failure with "Reload" and no row, never a stale or false figure.
import '../../../core/i18n/lazy/repos';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { loadOpenCounts, type OpenCount, type OpenCounts } from '../../../core/repos/openCounts';
import { sendErrorCode } from '../../../core/tasks/send';
import { Card } from '../../calm/Card';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Info } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { type HubReadView, ReadState } from '../../calm/ReadState';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useTableSort } from '../../calm/useTableSort';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { BUTTON } from '../members/ActionDialog';
import { useChanges } from '../repos/hooks';

/** The address of the landing page of `org`. */
export const openPullsPath = (org: string): string => `/o/${encodeURIComponent(org)}/open-pulls`;

/** The read of the counts of `org`: the answer, the code of the newest failure and "Reload". */
export interface OpenCountsRead extends HubReadView {
  readonly answer: OpenCounts | null;
}

/** The counts of `org`, read again on every live frame and on "Reload"; an answer a newer read replaced is dropped. A
 *  failed read drops the rows it replaced, so no figure looks current that is not. */
export function useOpenCounts(org: string): OpenCountsRead {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [again, setAgain] = useState(0);
  const [state, setState] = useState<{
    readonly org: string;
    readonly answer: OpenCounts | null;
    readonly error: string | null;
  } | null>(null);
  useEffect(() => {
    let current = true;
    loadOpenCounts(app.tasks, org).then(
      (answer) => {
        if (current) setState({ org, answer, error: null });
      },
      (failure: unknown) => {
        if (current) setState({ org, answer: null, error: sendErrorCode(failure) });
      },
    );
    return () => {
      current = false;
    };
  }, [app, org, changes, again]);
  const reload = useCallback(() => setAgain((value) => value + 1), []);
  const mine = state?.org === org ? state : null;
  return { answer: mine?.answer ?? null, error: mine?.error ?? null, reload };
}

/** The count of one repository: the number, or a dash where the hub holds none. */
function Count({ open }: { readonly open: number | null }) {
  const { t, locale } = useI18n();
  return open === null ? (
    <span data-testid="open-pulls.absent">{t('repos.ci.absent')}</span>
  ) : (
    <>{formatNumber(open, locale)}</>
  );
}

/** The state of the read: "Reading…", or the failure with its reason and "Reload". */
function Read({ read }: { readonly read: OpenCountsRead }) {
  return <ReadState read={read} failed="repos.open.failed" loading="repos.open.loading" testId="open-pulls" />;
}

/** The sentence of a setting without a repository. */
function Empty() {
  const { t } = useI18n();
  return (
    <p className="text-sm text-gray-600" data-testid="open-pulls.empty">
      {t('repos.open.empty')}
    </p>
  );
}

const FIELD = 'min-h-11 w-full min-w-0 rounded-[10px] border border-gray-300 bg-white px-3 text-sm md:min-h-10';
const FIELD_LABEL = 'flex min-w-0 flex-col gap-1 text-xs font-medium text-gray-600';
const QUIET =
  'inline-flex min-h-11 items-center rounded-lg px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';
const TILE_BUTTON =
  'after:absolute after:inset-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const MORE_LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8';

/** The columns of the card table: the repository and GitHub's open pull requests of it. */
function useColumns(): Column<OpenCount>[] {
  const { t } = useI18n();
  return [
    {
      id: 'repo',
      header: t('repos.open.column.repo'),
      kind: 'title',
      sortable: true,
      cell: (row) => row.repo,
      sortValue: (row) => row.repo,
    },
    {
      id: 'open',
      header: t('repos.open.column.open'),
      kind: 'num',
      sortable: true,
      cell: (row) => <Count open={row.open} />,
      sortValue: (row) => row.open,
    },
  ];
}

/** The landing page in the DFX Work design (the prototype's repositories page with the figures this page has): the
 *  head with "All repositories", the search card (it applies while typing, over every repository of the setting),
 *  the ring tiles of the hub's two figures – the tile of the repositories without a current count also filters the
 *  table to them – and the card table of the first ten repositories, then "Show all {n}". */
function Landing({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const read = useOpenCounts(org);
  const answer = read.answer;
  const [query, setQuery] = useState('');
  const [uncounted, setUncounted] = useState(false);
  const columns = useColumns();
  const needle = query.trim().toLowerCase();
  const rows = useMemo(
    () =>
      (answer?.repos ?? []).filter(
        (row) => (!uncounted || row.open === null) && (needle === '' || row.repo.toLowerCase().includes(needle)),
      ),
    [answer, uncounted, needle],
  );
  const sorted = useTableSort(columns, rows, { locale });
  const all = `${openPullsPath(org)}/all`;
  // the summary (C14): the hub's two figures as they are (E-58)
  const figures = (counts: OpenCounts): Figure[] => [
    {
      id: 'total',
      label: t('repos.open.figure.total'),
      ring: 'busy',
      value: counts.total === null ? t('repos.ci.absent') : formatNumber(counts.total, locale),
    },
    {
      id: 'uncounted',
      label: t('repos.open.figure.uncounted'),
      ring: 'warn',
      value: (
        <button
          type="button"
          className={TILE_BUTTON}
          aria-pressed={uncounted}
          onClick={() => setUncounted(!uncounted)}
          data-testid="open-pulls.filter.uncounted"
        >
          {formatNumber(counts.uncounted, locale)}
        </button>
      ),
      ...(counts.uncounted > 0 && { tone: 'warn' as const }),
    },
  ];
  return (
    <Page
      head={
        <PageHead
          info={
            <Info topic={t('repos.open.title')} testId="open-pulls.info">
              {t('repos.open.intro')}
            </Info>
          }
          title={t('repos.open.title')}
          testId="open-pulls"
          tools={
            // the prototype's pair: "Manage the list" (the organization's setting of this page) and the full list
            <>
              <Link
                className={BUTTON}
                to={`/o/${encodeURIComponent(org)}/settings/pull-overview`}
                data-testid="open-pulls.manage"
              >
                {t('repos.open.manage')}
              </Link>
              <Link className={BUTTON} to={all} data-testid="open-pulls.all.open">
                {t('repos.open.all.open')}
              </Link>
            </>
          }
        />
      }
      testId="open-pulls"
    >
      <Read read={read} />
      {answer !== null &&
        (answer.repos.length === 0 ? (
          <Empty />
        ) : (
          <>
            <Card testId="open-pulls.filters">
              <form
                role="search"
                className="flex min-w-0 flex-wrap items-end gap-4 p-4"
                onSubmit={(event) => event.preventDefault()}
              >
                <label className={`${FIELD_LABEL} basis-80 grow`}>
                  {t('repos.open.all.search')}
                  <input
                    type="search"
                    className={FIELD}
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    data-testid="open-pulls.filter.search"
                  />
                </label>
              </form>
            </Card>
            <Card
              title={t('repos.open.title')}
              tools={
                uncounted ? (
                  <button
                    type="button"
                    className={QUIET}
                    onClick={() => setUncounted(false)}
                    data-testid="open-pulls.filter.clear"
                  >
                    {t('repos.open.clear')}
                  </button>
                ) : undefined
              }
              testId="open-pulls.tiles"
            >
              <div className="px-4 pb-4">
                <Overview figures={figures(answer)} testId="open-pulls.overview" />
              </div>
            </Card>
            {/* no number beside the title: the rows are narrowed by "not counted" and the search in the browser, the
                hub's figures are the overview's (rule E-58) */}
            <Card title={t('repos.open.repos')} testId="open-pulls.repos">
              <div className="border-t border-gray-200">
                <ResponsiveTable<OpenCount>
                  label={t('repos.open.label')}
                  columns={columns}
                  rows={sorted.rows}
                  getKey={(row) => row.repo}
                  limit={OVERVIEW_LIMIT}
                  sort={sorted.sort}
                  onSort={sorted.onSort}
                  rowAttributes={(row) => ({ 'data-repo': row.repo })}
                  empty={t('repos.open.none')}
                  testId="open-pulls.table"
                />
              </div>
              {answer.repos.length > OVERVIEW_LIMIT && (
                <div className="border-t border-gray-200 px-4 py-2">
                  <Link
                    className={MORE_LINK}
                    to={all}
                    data-testid="open-pulls.overview.show-all"
                    data-total={answer.repos.length}
                  >
                    {t('calm.overview.show-all', { count: formatNumber(answer.repos.length, locale) })}
                  </Link>
                </div>
              )}
            </Card>
          </>
        ))}
    </Page>
  );
}

export function OpenPullsScreen() {
  const { org } = useParams() as { readonly org: string };
  return <Landing org={org} />;
}

/** One row of the full table: the repository and its count, as a row of the landing page shows them. */
function OpenPullLine({ item }: RowProps<OpenCount>) {
  const { t } = useI18n();
  return (
    <div
      className="flex min-h-11 min-w-0 flex-wrap items-center justify-between gap-2"
      data-testid="open-pulls.all.row"
    >
      <span className="min-w-0 [overflow-wrap:anywhere]">{item.repo}</span>
      <span className="text-sm text-gray-700">
        <span className="sr-only">{t('repos.open.column.open')}: </span>
        <Count open={item.open} />
      </span>
    </div>
  );
}

function All({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const read = useOpenCounts(org);
  return (
    <FullListPage<OpenCount>
      title={t('repos.open.all.title')}
      back={{ to: openPullsPath(org), label: t('repos.open.title') }}
      listId="open-pulls.all"
      items={read.answer?.repos ?? []}
      getKey={(item) => item.repo}
      Row={OpenPullLine}
      rowAttributes={(item) => ({ 'data-repo': item.repo })}
      text={(item) => item.repo}
      searchLabel={t('repos.open.all.search')}
      ready={read.answer !== null}
      empty={read.answer === null ? <Read read={read} /> : <Empty />}
      testId="open-pulls.all"
    />
  );
}

export function AllOpenPullsScreen() {
  const { org } = useParams() as { readonly org: string };
  return <All org={org} />;
}
