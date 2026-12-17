// The repository overview of an organization (ADR-1035 section 7 as ADR-1137 section 9 keeps it): the landing page
// `/o/:org/repos` - two summary figures (the blocked repositories and the superseded pull requests, which no column
// shows), the notes of a red develop or staging (it blocks every merge there) and of a reader that does not read, the
// table with one row per core repository (open, drafts, conflicts, red CI, ready to merge, open issues, CI of develop /
// staging / main, the age of the read or the reader's state) and the total row with the hub's totals (the one place of
// the column totals: no figure repeats them), at most ten rows with "Show all" to `/o/:org/repos/all` - and that
// sub-page with every repository. It reads `GET /v1/orgs/{org}/pulls/summary` (ADR-1137 section 7) and again on every
// frame `pulls` of the org (`useSummary`). The page shows the hub's figures as they are and computes none (owner rule
// 2026-12-10); the open pull requests the user ignores are left out by the hub, the page names how many.
import '../../../core/i18n/lazy/repos';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { COUNTS, type RepoRow, type RepoSummary } from '../../../core/repos/overview';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useSummary } from './hooks';
import {
  BlockedNote,
  Branches,
  ReaderNote,
  ReadState,
  repoLabel,
  repoPath,
  Status,
  TOTAL_ID,
  useColumns,
} from './parts';

/** The total row: the hub's totals under the label "Total". */
export function totalRow(summary: RepoSummary, label: string): RepoRow {
  return {
    id: TOTAL_ID,
    repo: label,
    alias: null,
    readAt: null,
    readError: null,
    private: null,
    reader: { state: 'ok', resetAt: null },
    blocked: false,
    branches: { develop: null, staging: null, main: null },
    counts: Object.fromEntries(COUNTS.map((name) => [name, summary.totals[name]])) as RepoRow['counts'],
    ignored: summary.ignored,
  };
}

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

function Landing({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  // the summary: what the table does not show - the repositories whose red develop or staging blocks every merge and
  // the superseded pull requests, both as the hub counted them (the totals of the columns stand in the total row)
  const figures = (summary: RepoSummary): Figure[] => [
    {
      id: 'blocked',
      label: t('repos.figure.blocked'),
      value: formatNumber(summary.blocked, locale),
      ...(summary.blocked > 0 && { tone: 'bad' as const }),
    },
    {
      id: 'superseded',
      label: t('repos.figure.superseded'),
      value: formatNumber(summary.totals.superseded, locale),
    },
  ];
  const status = useSummary(org);
  const columns = useColumns(org);
  const summary = status.kind === 'ready' ? status.summary : null;
  const shown = summary === null ? [] : summary.repos.slice(0, OVERVIEW_LIMIT);
  const rows = summary === null || shown.length === 0 ? shown : [...shown, totalRow(summary, t('repos.total'))];
  return (
    <main
      className="mx-auto flex w-full min-w-0 max-w-6xl flex-col gap-4 p-4 md:gap-6 md:p-6 lg:px-8"
      data-testid="repos.screen"
    >
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="repos.title">
          {t('repos.title')}
        </h1>
      </header>
      <p className="text-sm text-gray-700">{t('repos.intro')}</p>
      <Status status={status} />
      {summary !== null && (
        <>
          <ReaderNote repos={summary.repos} />
          <BlockedNote repos={summary.repos} />
          <IgnoredNote count={summary.ignored} />
          {summary.repos.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="repos.empty">
              {t('repos.empty')}
            </p>
          ) : (
            <Overview
              figures={figures(summary)}
              total={summary.repos.length}
              limit={OVERVIEW_LIMIT}
              allTo={`${repoPath(org)}/all`}
              testId="repos.overview"
            >
              <ResponsiveTable<RepoRow>
                label={t('repos.title')}
                columns={columns}
                rows={rows}
                getKey={(row) => row.id}
                limit={OVERVIEW_LIMIT + 1}
                rowAttributes={(row) => ({ 'data-repo': row.id, 'data-blocked': String(row.blocked) })}
                testId="repos.table"
              />
            </Overview>
          )}
        </>
      )}
    </main>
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

function All({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const status = useSummary(org);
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
      ready={status.kind === 'ready'}
      intro={
        status.kind === 'ready' ? (
          <div className="flex flex-col gap-2">
            <ReaderNote repos={status.summary.repos} />
            <BlockedNote repos={status.summary.repos} />
          </div>
        ) : (
          <Status status={status} />
        )
      }
      empty={
        status.kind === 'ready' ? (
          <p className="text-sm text-gray-600" data-testid="repos.empty">
            {t('repos.empty')}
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
