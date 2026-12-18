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
//
// The landing page has the compact look the owner chose on 2026-12-18: the heading "<org> · Open PRs" with the time of
// the newest answer of the Agent API beside it - the time the page read the hub, never a claim on how fresh GitHub's
// figures are -, the hub's summary in one line, and the framed two-column table at most 680 px wide. Besides the live
// frames the page reads again `FALLBACK_MS` after its newest read while it is visible, through the same Agent API
// endpoint, never while a read of it still runs.
import '../../../core/i18n/lazy/repos';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { loadOpenCounts, type OpenCount, type OpenCounts } from '../../../core/repos/openCounts';
import { orgEntry } from '../../../core/store/slices/orgs';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { type HubReadView, ReadState } from '../../calm/ReadState';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useChanges } from '../repos/hooks';
import { useDirectory } from '../tasks/hooks';

/** The address of the landing page of `org`. */
export const openPullsPath = (org: string): string => `/o/${encodeURIComponent(org)}/open-pulls`;

/** The fallback beside the live frames: the page reads again this long after its newest read, while it is visible. */
export const FALLBACK_MS = 20_000;
/** How often the page checks whether the fallback is due (a check sends nothing). */
const FALLBACK_CHECK_MS = 1_000;

/** The read of the counts of `org`: the answer, the code of the newest failure and "Reload". */
export interface OpenCountsRead extends HubReadView {
  readonly answer: OpenCounts | null;
  /** When the newest answer of the Agent API for `org` arrived (Unix milliseconds), null before the first. */
  readonly readAt: number | null;
}

const visible = (): boolean => typeof document === 'undefined' || document.visibilityState !== 'hidden';

/** The counts of `org`, read again on every live frame, on "Reload" and as the visible-only fallback; an answer a newer
 *  read replaced is dropped. A failed read drops the rows it replaced, so no figure looks current that is not; the
 *  time of the newest answer stays. */
export function useOpenCounts(org: string): OpenCountsRead {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const [again, setAgain] = useState(0);
  const [state, setState] = useState<{
    readonly org: string;
    readonly answer: OpenCounts | null;
    readonly error: string | null;
    readonly readAt: number | null;
  } | null>(null);
  // the reads still running (also one a newer read replaced) and when the newest started: the fallback adds no read
  // beside a running one and none sooner than `FALLBACK_MS` after the newest
  const running = useRef(0);
  const started = useRef(0);
  useEffect(() => {
    let current = true;
    running.current += 1;
    started.current = Date.now();
    loadOpenCounts(app.tasks, org)
      .then(
        (answer) => {
          if (current) setState({ org, answer, error: null, readAt: Date.now() });
        },
        (failure: unknown) => {
          if (current)
            setState((before) => ({
              org,
              answer: null,
              error: sendErrorCode(failure),
              readAt: before?.org === org ? before.readAt : null,
            }));
        },
      )
      .finally(() => {
        running.current -= 1;
      });
    return () => {
      current = false;
    };
  }, [app, org, changes, again]);
  useEffect(() => {
    const due = () => {
      if (!visible() || running.current > 0 || Date.now() - started.current < FALLBACK_MS) return;
      setAgain((value) => value + 1);
    };
    const timer = window.setInterval(due, FALLBACK_CHECK_MS);
    document.addEventListener('visibilitychange', due);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', due);
    };
  }, []);
  const reload = useCallback(() => setAgain((value) => value + 1), []);
  const mine = state?.org === org ? state : null;
  return { answer: mine?.answer ?? null, error: mine?.error ?? null, readAt: mine?.readAt ?? null, reload };
}

/** The count of one repository: the number, or a dash where the hub holds none (a zero the hub counts is a zero). */
function Count({ open }: { readonly open: number | null }) {
  const { t, locale } = useI18n();
  return open === null ? (
    <span data-testid="open-pulls.absent">{t('repos.ci.absent')}</span>
  ) : (
    <>{formatNumber(open, locale)}</>
  );
}

/** The heading: the organization's name as its directory names it, then "Open PRs"; without a name "Open PRs" alone. */
function Heading({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const verified = useStore((state) => orgEntry(state.orgs, org).log !== null, app.store);
  const name = useDirectory(org, verified).orgName;
  return (
    <h1 className="min-w-0 text-lg font-bold text-gray-900 [overflow-wrap:anywhere]" data-testid="open-pulls.title">
      {name === null ? t('repos.open.heading.unnamed') : t('repos.open.heading', { org: name })}
    </h1>
  );
}

/** The time of the newest answer of the Agent API, named as such; nothing before the first. */
function ReadAt({ at }: { readonly at: number | null }) {
  const { t } = useI18n();
  if (at === null) return null;
  return (
    <p
      className="flex min-w-0 flex-wrap items-center gap-x-1 text-xs text-gray-600"
      data-testid="open-pulls.read-at"
      data-at={at}
    >
      <span>{t('repos.open.read-at')}</span>
      <TimeLabel at={at} testId="open-pulls.read-at.time" />
    </p>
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
    {
      id: 'repo',
      header: t('repos.open.column.repo'),
      cell: (row) => <span className="font-medium text-blue-800">{row.repo}</span>,
    },
    {
      id: 'open',
      header: t('repos.open.column.open'),
      align: 'end',
      cell: (row) => (
        <span className="font-bold tabular-nums text-gray-900">
          <Count open={row.open} />
        </span>
      ),
    },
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
    <main className="mx-auto flex w-full min-w-0 max-w-[680px] flex-col gap-3 p-4" data-testid="open-pulls">
      <header className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <Heading org={org} />
        <ReadAt at={read.readAt} />
      </header>
      <Read read={read} />
      {answer !== null &&
        (answer.repos.length === 0 ? (
          <Empty />
        ) : (
          <Overview
            figures={figures(answer)}
            inline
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
              framed
              rowAttributes={(row) => ({ 'data-repo': row.repo })}
              testId="open-pulls.table"
            />
          </Overview>
        ))}
      <p className="text-xs text-gray-600" data-testid="open-pulls.intro">
        {t('repos.open.intro')}
      </p>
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
