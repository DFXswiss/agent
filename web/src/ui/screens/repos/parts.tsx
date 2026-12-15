// Shared parts of the repository overview's pages (ADR-1035 section 7 as ADR-1137 section 9 keeps it): the CI state of
// a branch, the state of a repository's newest read with the reader's state in plain words, the table of the
// repositories and the notes of a red develop or staging and of a reader that does not read.
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { BRANCHES, type CiState, type Count, type Reader, type RepoRow } from '../../../core/repos/overview';
import type { Column } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';

export const CI_TONE: Readonly<Record<CiState, string>> = {
  success: 'text-green-800',
  failure: 'font-semibold text-red-800',
  pending: 'text-amber-800',
  none: 'text-gray-700',
};

/** The ID of the total row of the table (no repository: it never links). */
export const TOTAL_ID = 'total';

/** The page of the overview, or with `repo` (`owner/name`) the page of that repository. */
export function repoPath(org: string, repo?: string): string {
  const base = `/o/${encodeURIComponent(org)}/repos`;
  if (repo === undefined) return base;
  const [owner = '', name = ''] = repo.split('/');
  return `${base}/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`;
}

/** How a row names its repository: `owner/name`, else its alias. */
export const repoLabel = (row: Pick<RepoRow, 'repo' | 'alias'>): string => row.repo ?? row.alias ?? '';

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

/** The texts of the read errors of the hub's reader (`hub.core_repo.read_error`); any other code reads as a failed
 *  read whose cause the page does not know. */
const READ_ERRORS: Readonly<Record<string, string>> = {
  alias_unmapped: 'repos.read.error.alias_unmapped',
  not_installed: 'repos.read.error.not_installed',
  forbidden: 'repos.read.error.forbidden',
};

/** The reader's state in plain words where it does not read: "not configured", "throttled until …". */
export function ReaderLabel({ reader }: { readonly reader: Reader }) {
  const { t } = useI18n();
  if (reader.state === 'not_configured') {
    return (
      <span className="text-amber-800" data-testid="repos.reader" data-state="not_configured">
        {t('repos.reader.not_configured')}
      </span>
    );
  }
  if (reader.state === 'throttled') {
    return (
      <span className="text-amber-800" data-testid="repos.reader" data-state="throttled">
        {reader.resetAt === null ? (
          t('repos.reader.throttled')
        ) : (
          <>
            {t('repos.reader.throttled.until')}{' '}
            <TimeLabel at={Date.parse(reader.resetAt)} variant="exact" plain testId="repos.reader.reset" />
          </>
        )}
      </span>
    );
  }
  return null;
}

/** The newest read of a repository: why it failed, the reader's state where it does not read, its age (the exact time
 *  on demand) or "not read yet". */
export function ReadState({ row }: { readonly row: RepoRow }) {
  const { t } = useI18n();
  if (row.readError !== null) {
    return (
      <span className="text-red-800" data-testid="repos.read-error" data-code={row.readError}>
        {t(READ_ERRORS[row.readError] ?? 'repos.read.error.other')}
      </span>
    );
  }
  if (row.reader.state !== 'ok') return <ReaderLabel reader={row.reader} />;
  if (row.readAt === null) return <span data-testid="repos.read-never">{t('repos.read.never')}</span>;
  return <TimeLabel at={Date.parse(row.readAt)} testId="repos.read-at" />;
}

/** The columns of the table of repositories (the hub's figures, a link to each repository's pull requests). */
export function useColumns(org: string): Column<RepoRow>[] {
  const { t, locale } = useI18n();
  const number = (name: Count) => (row: RepoRow) => {
    const value = row.counts[name];
    return value === null ? t('repos.ci.absent') : formatNumber(value, locale);
  };
  return [
    {
      id: 'repo',
      header: t('repos.column.repo'),
      cell: (row) =>
        row.id === TOTAL_ID ? (
          <strong data-testid="repos.total">{row.repo}</strong>
        ) : row.repo === null ? (
          <span className="text-gray-700" data-testid="repos.row.alias">
            {repoLabel(row)}
          </span>
        ) : (
          <Link className="text-blue-800 underline" to={repoPath(org, row.repo)} data-testid="repos.row.link">
            {row.repo}
          </Link>
        ),
    },
    { id: 'open', header: t('repos.column.open'), cell: number('open'), align: 'end' },
    { id: 'draft', header: t('repos.column.draft'), cell: number('draft'), align: 'end', priority: 2 },
    { id: 'conflict', header: t('repos.column.conflict'), cell: number('conflict'), align: 'end' },
    { id: 'red', header: t('repos.column.red'), cell: number('red'), align: 'end' },
    { id: 'ready', header: t('repos.column.ready'), cell: number('merge_ready'), align: 'end', priority: 2 },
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

/** The state of a read: "reading", or why it failed (the error catalog's title of the code). */
export function Status({
  status,
}: {
  readonly status:
    { readonly kind: 'loading' } | { readonly kind: 'error'; readonly code: string } | { readonly kind: 'ready' };
}) {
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
  const blocked = repos.filter((row) => row.blocked).map(repoLabel);
  if (blocked.length === 0) return null;
  return (
    <p role="alert" className="rounded-lg border border-red-300 bg-red-50 p-3 text-red-900" data-testid="repos.blocked">
      {t('repos.blocked', { repos: blocked.join(', ') })}
    </p>
  );
}

/** The note of a reader that does not read (one reader for every repository: the first row that says so names it). */
export function ReaderNote({ repos }: { readonly repos: readonly RepoRow[] }) {
  const { t } = useI18n();
  const reader = repos.find((row) => row.reader.state !== 'ok')?.reader;
  if (reader === undefined) return null;
  return (
    <p className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-amber-900" data-testid="repos.reader.note">
      {t(reader.state === 'not_configured' ? 'repos.reader.note.not_configured' : 'repos.reader.note.throttled')}{' '}
      <ReaderLabel reader={reader} />
    </p>
  );
}
