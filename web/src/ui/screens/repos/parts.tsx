// Shared parts of the repository overview's pages (ADR-1035): the CI state of a branch, the figures of the overview,
// the table of the repositories and the note of a red develop or staging.
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { BRANCHES, type CiState, type Count, type RepoRow } from '../../../core/repos/overview';
import type { Figure } from '../../calm/Overview';
import type { Column } from '../../calm/ResponsiveTable';
import { useI18n } from '../../i18n';

export const CI_TONE: Readonly<Record<CiState, string>> = {
  success: 'text-green-800',
  failure: 'font-semibold text-red-800',
  pending: 'text-amber-800',
  none: 'text-gray-700',
};

/** The ID of the total row of the table (no watched entry: it never links). */
export const TOTAL_ID = 'total';

export function repoPath(org: string, watch?: string): string {
  const base = `/o/${encodeURIComponent(org)}/repos`;
  return watch === undefined ? base : `${base}/${encodeURIComponent(watch)}`;
}

export function CiLabel({ state, branch }: { readonly state: CiState | null; readonly branch: string }) {
  const { t } = useI18n();
  if (state === null) {
    return (
      <span className="text-gray-500" data-testid="repos.ci" data-branch={branch} data-state="absent">
        {t('repos.ci.absent')}
      </span>
    );
  }
  return (
    <span className={CI_TONE[state]} data-testid="repos.ci" data-branch={branch} data-state={state}>
      {t(`repos.ci.${state}`)}
    </span>
  );
}

export function Branches({ row }: { readonly row: RepoRow }) {
  return (
    <span className="flex flex-wrap gap-1">
      {BRANCHES.map((branch, index) => (
        <span key={branch}>
          <CiLabel state={row.branches[branch]} branch={branch} />
          {index < BRANCHES.length - 1 && <span aria-hidden="true"> / </span>}
        </span>
      ))}
    </span>
  );
}

const FIGURES: readonly Count[] = ['open', 'draft', 'conflict', 'red', 'ready', 'open_issues'];

/** The hub's totals as the summary figures of the overview. */
export function useFigures(totals: Readonly<Record<Count, number>>): Figure[] {
  const { t, locale } = useI18n();
  return FIGURES.map((name): Figure => {
    const figure: Figure = { id: name, label: t(`repos.figure.${name}`), value: formatNumber(totals[name], locale) };
    return (name === 'red' || name === 'conflict') && totals[name] > 0 ? { ...figure, tone: 'bad' } : figure;
  });
}

/** The columns of the table of repositories (the hub's figures, a link to each repository's pull requests). */
export function useColumns(org: string): Column<RepoRow>[] {
  const { t, locale } = useI18n();
  const number = (name: Count) => (row: RepoRow) => formatNumber(row.counts[name], locale);
  return [
    {
      id: 'repo',
      header: t('repos.column.repo'),
      cell: (row) =>
        row.id === TOTAL_ID ? (
          <strong data-testid="repos.total">{row.repo}</strong>
        ) : row.repo === null ? (
          <span className="text-gray-600" data-testid="repos.locked">
            {t('repos.locked')}
          </span>
        ) : (
          <Link className="text-blue-800 underline" to={repoPath(org, row.id)} data-testid="repos.row.link">
            {row.repo}
          </Link>
        ),
    },
    { id: 'open', header: t('repos.column.open'), cell: number('open'), align: 'end' },
    { id: 'draft', header: t('repos.column.draft'), cell: number('draft'), align: 'end', priority: 2 },
    { id: 'conflict', header: t('repos.column.conflict'), cell: number('conflict'), align: 'end' },
    { id: 'red', header: t('repos.column.red'), cell: number('red'), align: 'end' },
    { id: 'ready', header: t('repos.column.ready'), cell: number('ready'), align: 'end', priority: 2 },
    { id: 'issues', header: t('repos.column.issues'), cell: number('open_issues'), align: 'end', priority: 3 },
    { id: 'ci', header: t('repos.column.ci'), cell: (row) => <Branches row={row} />, priority: 2 },
    {
      id: 'read',
      header: t('repos.column.read'),
      priority: 3,
      cell: (row) =>
        row.readError !== null ? (
          <span className="text-red-800" data-testid="repos.read-error">
            {t('repos.read.error', { code: row.readError })}
          </span>
        ) : row.readAt === null ? (
          t('repos.read.never')
        ) : (
          <time dateTime={row.readAt}>{row.readAt.slice(11, 19)}</time>
        ),
    },
  ];
}

/** The note of the repositories whose `develop` or `staging` is red: it blocks every merge there. */
export function BlockedNote({ repos }: { readonly repos: readonly RepoRow[] }) {
  const { t } = useI18n();
  const blocked = repos.filter((row) => row.blocked).map((row) => row.repo ?? t('repos.locked'));
  if (blocked.length === 0) return null;
  return (
    <p role="alert" className="rounded-lg border border-red-300 bg-red-50 p-3 text-red-900" data-testid="repos.blocked">
      {t('repos.blocked', { repos: blocked.join(', ') })}
    </p>
  );
}
