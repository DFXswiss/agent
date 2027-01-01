// Shared parts of the repository overview's pages (ADR-1035 section 7 as ADR-1137 section 9 keeps it): the state of a
// branch - the hub's verdict (ADR-4679), its CI while there is none -, the state of a repository's newest read with the
// reader's state in plain words, the table of the repositories and the notes of a red develop or staging and of a reader
// that does not read.
import { Link } from 'react-router-dom';
import { addressWith } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import {
  BRANCHES,
  branchState,
  type CiState,
  type Count,
  type Reader,
  type RepoRow,
  type RepoSummary,
} from '../../../core/repos/overview';
import { ReadState as HubReadState } from '../../calm/ReadState';
import { type Column, ROW_HIT, type TableFooter } from '../../calm/ResponsiveTable';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import { CauseWords } from './light';
import { RedSince } from './verdicts';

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

/** The list page of every pull request of `repo`. */
export const repoPullsPath = (org: string, repo: string): string => `${repoPath(org, repo)}/pulls`;

/** The list page of everything behind the red branches of `repo` (ADR-4679). */
export const repoBranchesPath = (org: string, repo: string): string => `${repoPath(org, repo)}/branches`;

/** The key of the address for what the overview shows alone (`RepoShow`), on the page and on its list page. */
export const SHOW_KEY = 'show';

/** The page of the measuring runs (ADR-2852). */
export function measuringPath(org: string): string {
  return `/o/${encodeURIComponent(org)}/repos/measuring`;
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
  // the design's ring with the state's word (the prototype's `ciRing`)
  return (
    <span className="inline-flex" data-testid="repos.ci" data-branch={branch} data-state={state}>
      <StateLabel label={t(`repos.ci.${state}`)} tone={CI_RING[state]} code={state} />
    </span>
  );
}

/** The tone of the ring of a branch's CI state. */
const CI_RING: Readonly<Record<CiState, Tone>> = {
  success: 'good',
  failure: 'bad',
  pending: 'busy',
  none: 'neutral',
};

/** The state of develop, staging and main, each after its name; with `unjudged` only of those without a verdict of the
 *  hub, for the page whose card shows the others. */
export function Branches({ row, unjudged = false }: { readonly row: RepoRow; readonly unjudged?: boolean }) {
  const shown = BRANCHES.filter((branch) => !unjudged || !row.lights.some((light) => light.branch === branch));
  if (shown.length === 0) return null;
  return (
    <span className="flex flex-wrap gap-1" data-testid="repos.branches">
      {shown.map((branch, index) => (
        <span key={branch}>
          <span className="text-gray-700">{branch} </span>
          <CiLabel state={branchState(row, branch)} branch={branch} />
          <RedSince light={row.lights.find((light) => light.branch === branch)} />
          {index < shown.length - 1 && <span aria-hidden="true"> / </span>}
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

/** A count of the hub in the table: the number, or a dash where the hub holds none. */
function useCount(): (value: number | null) => string {
  const { t, locale } = useI18n();
  return (value) => (value === null ? t('repos.ci.absent') : formatNumber(value, locale));
}

/** The columns of the table of repositories as the design's card table (the prototype's `repoTable`): the repository
 *  (a link to its pull requests over the whole row), develop, staging and main as rings, the hub's figures
 *  "Open", "Ready" and "Red CI", then "Conflicts", "Drafts" and "Issues" (which the prototype does not have; the latter
 *  two from `lg`) and the newest read. The hub orders the rows, so no column names a value to order them by here. */
export function useColumns(org: string): Column<RepoRow>[] {
  const { t } = useI18n();
  const count = useCount();
  const number = (name: Count, id: string, header: string, kind: 'num' | 'extra', priority?: 3): Column<RepoRow> => ({
    id,
    header,
    kind,
    ...(kind === 'extra' && { align: 'end' as const, numeric: true }),
    ...(priority !== undefined && { priority }),
    sortable: true,
    cell: (row) =>
      kind === 'extra' ? (
        <span className="font-mono text-xs text-gray-500">{count(row.counts[name])}</span>
      ) : (
        count(row.counts[name])
      ),
  });
  const branch = (name: (typeof BRANCHES)[number]): Column<RepoRow> => ({
    id: name,
    header: name,
    kind: 'status',
    cell: (row) => (
      <>
        <CiLabel state={branchState(row, name)} branch={name} />
        <CauseWords light={row.lights.find((light) => light.branch === name)} />
        <RedSince light={row.lights.find((light) => light.branch === name)} />
      </>
    ),
  });
  return [
    {
      id: 'repo',
      header: t('repos.column.repo'),
      kind: 'title',
      sortable: true,
      cell: (row) =>
        row.repo === null ? (
          <span className="text-gray-700" data-testid="repos.row.alias">
            {repoLabel(row)}
          </span>
        ) : (
          <Link className={ROW_HIT} to={repoPath(org, row.repo)} data-testid="repos.row.link">
            {row.repo}
          </Link>
        ),
    },
    branch('develop'),
    branch('staging'),
    branch('main'),
    number('open', 'open', t('repos.column.open'), 'num'),
    number('merge_ready', 'ready', t('repos.column.ready'), 'num'),
    number('red', 'red', t('repos.column.red'), 'num'),
    number('conflict', 'conflict', t('repos.column.conflict'), 'extra'),
    number('draft', 'draft', t('repos.column.draft'), 'extra', 3),
    number('open_issues', 'issues', t('repos.column.issues'), 'extra', 3),
    {
      id: 'read',
      header: t('repos.column.read'),
      kind: 'time',
      cell: (row) => <ReadState row={row} />,
    },
  ];
}

/** The last row of the table: the hub's totals under "Total" (the one place of the column totals). */
export function useTotalFooter(summary: RepoSummary): TableFooter {
  const { t } = useI18n();
  const count = useCount();
  const total = summary.totals;
  return {
    label: t('repos.total'),
    cells: {
      repo: <strong data-testid="repos.total">{t('repos.total')}</strong>,
      open: count(total.open),
      ready: count(total.merge_ready),
      red: count(total.red),
      conflict: count(total.conflict),
      draft: count(total.draft),
      issues: count(total.open_issues),
    },
    attributes: { 'data-repo': TOTAL_ID },
  };
}

/** The state of a read: "reading", or why it failed and "Reload" (`calm/ReadState.tsx`). */
export function Status({
  status,
  reload,
}: {
  readonly status:
    { readonly kind: 'loading' } | { readonly kind: 'error'; readonly code: string } | { readonly kind: 'ready' };
  readonly reload: () => void;
}) {
  return (
    <HubReadState
      read={{
        answer: status.kind === 'ready' ? status : null,
        error: status.kind === 'error' ? status.code : null,
        reload,
      }}
      failed="repos.failed"
      loading="repos.loading"
      testId="repos"
    />
  );
}

/** The note of the repositories whose `develop` or `staging` is red; no merge waits for it. The hub names the first ten
 *  (`names`) of `total`; with more, the link leads to all of them. */
export function BlockedNote({
  org,
  names,
  total,
}: {
  readonly org: string;
  readonly names: readonly string[];
  readonly total: number;
}) {
  const { t, locale } = useI18n();
  if (names.length === 0) return null;
  return (
    <p role="alert" className="rounded-lg border border-red-300 bg-red-50 p-4 text-red-900" data-testid="repos.blocked">
      {t('repos.blocked', { repos: names.join(', ') })}
      {total > names.length && (
        <>
          {' '}
          <Link
            className="inline-flex min-h-11 items-center underline"
            to={addressWith(`${repoPath(org)}/all`, { [SHOW_KEY]: 'blocked' })}
            data-testid="repos.blocked.show-all"
            data-total={total}
          >
            {t('calm.overview.show-all', { count: formatNumber(total, locale) })}
          </Link>
        </>
      )}
    </p>
  );
}

/** The note of a reader that does not read (one reader for every repository; null: it reads). */
export function ReaderNote({ reader }: { readonly reader: Reader | null }) {
  const { t } = useI18n();
  if (reader === null || reader.state === 'ok') return null;
  return (
    <p className="rounded-lg border border-amber-300 bg-amber-50 p-4 text-amber-900" data-testid="repos.reader.note">
      {t(reader.state === 'not_configured' ? 'repos.reader.note.not_configured' : 'repos.reader.note.throttled')}{' '}
      <ReaderLabel reader={reader} />
    </p>
  );
}
