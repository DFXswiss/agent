// Shared parts of the repository overview's pages (ADR-1035): the CI state of a branch, the state of an entry's newest
// read, the table of the repositories and the note of a red develop or staging.
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { BRANCHES, type CiState, type Count, type RepoRow } from '../../../core/repos/overview';
import type { Column } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { OverviewStatus } from './hooks';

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

/** The CI of develop, staging and main; `named` puts each branch's name before its state (every place but the table,
 *  whose column header names the branches). */
export function Branches({ row, named = false }: { readonly row: RepoRow; readonly named?: boolean }) {
  return (
    <span className="flex flex-wrap gap-1" data-testid="repos.branches">
      {BRANCHES.map((branch, index) => (
        <span key={branch}>
          {named && <span className="text-gray-700">{branch} </span>}
          <CiLabel state={row.branches[branch]} branch={branch} />
          {index < BRANCHES.length - 1 && <span aria-hidden="true"> / </span>}
        </span>
      ))}
    </span>
  );
}

/** The texts of the read errors: the codes the executor reports (`agent_runner.github.overview`) and `no_reader`,
 *  which the hub computes in each answer while the organization has no reader (`agent_hub.repos.store.NO_READER`,
 *  ADR-1035 section 2); any other code reads as a failed read whose cause the page does not know. */
const READ_ERRORS: Readonly<Record<string, string>> = {
  repo_unreadable: 'repos.read.error.repo_unreadable',
  github_not_connected: 'repos.read.error.github_not_connected',
  keys_missing: 'repos.read.error.keys_missing',
  no_reader: 'repos.read.error.no_reader',
};

/** The newest read of an entry: its age (the exact time on demand), "not read yet" or why it failed. */
export function ReadState({
  row,
}: {
  readonly row: { readonly readAt: string | null; readonly readError: string | null };
}) {
  const { t } = useI18n();
  if (row.readError !== null) {
    return (
      <span className="text-red-800" data-testid="repos.read-error" data-code={row.readError}>
        {t(READ_ERRORS[row.readError] ?? 'repos.read.error.other')}
      </span>
    );
  }
  if (row.readAt === null) return <span data-testid="repos.read-never">{t('repos.read.never')}</span>;
  return <TimeLabel at={Date.parse(row.readAt)} testId="repos.read-at" />;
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
    {
      id: 'ci',
      header: t('repos.column.ci'),
      cell: (row) => (row.id === TOTAL_ID ? null : <Branches row={row} />),
      priority: 2,
    },
    {
      id: 'read',
      header: t('repos.column.read'),
      priority: 3,
      cell: (row) => (row.id === TOTAL_ID ? null : <ReadState row={row} />),
    },
  ];
}

/** The state of a read of the overview: "reading", or why it failed (the error catalog's title of the code). */
export function Status({ status }: { readonly status: OverviewStatus }) {
  const { t, error } = useI18n();
  if (status.kind === 'loading') {
    return (
      <p className="text-sm text-gray-600" data-testid="repos.loading">
        {t('repos.loading')}
      </p>
    );
  }
  if (status.kind === 'error') {
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="repos.error" data-code={status.code}>
        {t('repos.failed', { error: error(status.code).title })}
      </p>
    );
  }
  return null;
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
