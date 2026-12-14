// The repository overview of an organization (ADR-1035 section 7): the landing page `/o/:org/repos` - two summary
// figures (the blocked repositories and the superseded pull requests, which no column shows), the note of a red
// develop or staging (it blocks every merge there), the table with one row per watched repository (open, drafts,
// conflicts, red CI, ready, open issues, CI of develop / staging / main, the age of the read) and the total row with
// the hub's totals (the one place of the column totals: no figure repeats them), at most ten rows with "Show all" to
// `/o/:org/repos/all` - and that sub-page with every repository. Live without a reload: every frame `repo_overview`
// of the org reads the overview again (`useOverview`). The page shows the hub's figures as they are and computes none
// (owner rule 2026-12-10).
import '../../../core/i18n/lazy/repos';
import { Link, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { COUNTS, type RepoOverview, type RepoRow } from '../../../core/repos/overview';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { Unlocking } from '../../unlock/Unlocking';
import { useOrgView } from '../tasks/hooks';
import { useOverview } from './hooks';
import { BlockedNote, Branches, repoPath, Status, TOTAL_ID, useColumns } from './parts';

/** The total row: the hub's totals under the label "Total". */
export function totalRow(overview: RepoOverview, label: string): RepoRow {
  return {
    id: TOTAL_ID,
    wgId: TOTAL_ID,
    repo: label,
    readAt: null,
    readError: null,
    private: null,
    blocked: false,
    ignored: 0,
    branches: { develop: null, staging: null, main: null },
    counts: Object.fromEntries(COUNTS.map((name) => [name, overview.totals[name]])) as RepoRow['counts'],
    pulls: null,
  };
}

function Landing({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  // the summary: what the table does not show - the repositories whose red develop or staging blocks every merge and
  // the superseded pull requests, both as the hub counted them (the totals of the columns stand in the total row)
  const figures = (overview: RepoOverview): Figure[] => [
    {
      id: 'blocked',
      label: t('repos.figure.blocked'),
      value: formatNumber(overview.blocked, locale),
      ...(overview.blocked > 0 && { tone: 'bad' as const }),
    },
    {
      id: 'superseded',
      label: t('repos.figure.superseded'),
      value: formatNumber(overview.totals.superseded, locale),
    },
  ];
  const status = useOverview(org);
  const columns = useColumns(org);
  const overview = status.kind === 'ready' ? status.overview : null;
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const shown = overview === null ? [] : overview.repos.slice(0, OVERVIEW_LIMIT);
  const rows = overview === null || shown.length === 0 ? shown : [...shown, totalRow(overview, t('repos.total'))];
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-4 p-4" data-testid="repos.screen">
      <header className="flex flex-wrap items-baseline justify-between gap-2">
        <h1 className="text-2xl font-semibold" data-testid="repos.title">
          {t('repos.title')}
        </h1>
        {admin && (
          <Link
            className="inline-flex min-h-11 items-center text-sm text-blue-800 underline"
            to={`${repoPath(org)}/manage`}
            data-testid="repos.manage"
          >
            {t('repos.manage')}
          </Link>
        )}
      </header>
      <p className="text-sm text-gray-700">{t('repos.intro')}</p>
      <Status status={status} />
      {overview !== null && (
        <>
          <BlockedNote repos={overview.repos} />
          {overview.repos.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="repos.empty">
              {t('repos.empty')}
            </p>
          ) : (
            <Overview
              figures={figures(overview)}
              total={overview.repos.length}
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
                rowAttributes={(row) => ({ 'data-watch': row.id, 'data-blocked': String(row.blocked) })}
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
  const { state } = useOrgView(org);
  if (state === null) return null;
  return (
    <Unlocking org={org} wg={state.defaultWg}>
      <Landing org={org} />
    </Unlocking>
  );
}

function RepoLine({ item }: RowProps<RepoRow & { readonly org: string }>) {
  const { t, locale } = useI18n();
  const count = (value: number) => formatNumber(value, locale);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 py-2" data-testid="repos.all.row">
      {item.repo === null ? (
        <span className="text-gray-600">{t('repos.locked')}</span>
      ) : (
        <Link className="text-blue-800 underline" to={repoPath(item.org, item.id)}>
          {item.repo}
        </Link>
      )}
      <span className="text-sm text-gray-700">
        {t('repos.column.open')} {count(item.counts.open)} · {t('repos.column.conflict')} {count(item.counts.conflict)}{' '}
        · {t('repos.column.red')} {count(item.counts.red)}
      </span>
      <Branches row={item} named />
    </div>
  );
}

function All({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const status = useOverview(org);
  const items = status.kind === 'ready' ? status.overview.repos.map((row) => ({ ...row, org })) : [];
  return (
    <FullListPage<RepoRow & { readonly org: string }>
      title={t('repos.all.title')}
      back={{ to: repoPath(org), label: t('repos.title') }}
      listId="repos.all"
      items={items}
      getKey={(item) => item.id}
      Row={RepoLine}
      text={(item) => item.repo ?? ''}
      searchLabel={t('repos.all.search')}
      ready={status.kind === 'ready'}
      intro={status.kind === 'ready' ? <BlockedNote repos={status.overview.repos} /> : <Status status={status} />}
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
  const { state } = useOrgView(org);
  if (state === null) return null;
  return (
    <Unlocking org={org} wg={state.defaultWg}>
      <All org={org} />
    </Unlocking>
  );
}
