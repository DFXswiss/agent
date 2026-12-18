// The open pull request overview of an organization (ADR-1516 as the owner's decision of 2026-12-18 on release #1560
// amends its section 4): a calm page like every other, without an exception to C2, C3, C14 or E-61.
//
// - The landing page `/o/:org/open-pulls` opens with its heading and its summary (C14): the open pull requests of the
//   repositories the hub holds a count of, and the repositories without a current count, both as the hub computes them
//   (E-58). Below it the first ten rows of the table "Repository" / "Open PRs" in the setting's order (C3) and "Show all
//   {n}" to the sub-page when the setting names more.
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
import { useCallback, useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { loadOpenCounts, type OpenCount, type OpenCounts } from '../../../core/repos/openCounts';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { type HubReadView, ReadState } from '../../calm/ReadState';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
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

function Landing({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const read = useOpenCounts(org);
  const answer = read.answer;
  const columns: Column<OpenCount>[] = [
    { id: 'repo', header: t('repos.open.column.repo'), cell: (row) => row.repo },
    { id: 'open', header: t('repos.open.column.open'), align: 'end', cell: (row) => <Count open={row.open} /> },
  ];
  // the summary (C14): the hub's two figures as they are (E-58)
  const figures = (counts: OpenCounts): Figure[] => [
    {
      id: 'total',
      label: t('repos.open.figure.total'),
      value: counts.total === null ? t('repos.ci.absent') : formatNumber(counts.total, locale),
    },
    {
      id: 'uncounted',
      label: t('repos.open.figure.uncounted'),
      value: formatNumber(counts.uncounted, locale),
      ...(counts.uncounted > 0 && { tone: 'warn' as const }),
    },
  ];
  return (
    <main
      className="mx-auto flex w-full min-w-0 max-w-3xl flex-col gap-4 p-4 md:gap-6 md:p-6 lg:px-8"
      data-testid="open-pulls"
    >
      <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="open-pulls.title">
        {t('repos.open.title')}
      </h1>
      <p className="text-sm text-gray-700">{t('repos.open.intro')}</p>
      <Read read={read} />
      {answer !== null &&
        (answer.repos.length === 0 ? (
          <Empty />
        ) : (
          <Overview
            figures={figures(answer)}
            total={answer.repos.length}
            limit={OVERVIEW_LIMIT}
            allTo={`${openPullsPath(org)}/all`}
            testId="open-pulls.overview"
          >
            <ResponsiveTable<OpenCount>
              label={t('repos.open.label')}
              columns={columns}
              rows={answer.repos}
              getKey={(row) => row.repo}
              limit={OVERVIEW_LIMIT}
              rowAttributes={(row) => ({ 'data-repo': row.repo })}
              testId="open-pulls.table"
            />
          </Overview>
        ))}
    </main>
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
