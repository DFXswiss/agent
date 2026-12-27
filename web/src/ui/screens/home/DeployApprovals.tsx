// The open deploy requests that wait for the signed-in person (ADR-849 section 7, `core/deploy/attention.ts`), shown like
// a task's decision, as a calm overview (REVIEW.md "Calm pages"): on Home above "Waiting for you" and at the head of
// the lists "Needs a decision" and "Waiting for me" at most the first ten (C3), each with its workgroup, since when it
// waits and until when it is valid (`TimeLabel`, C7) and the way to its approval page `/deploy/<target>/<request ID>`;
// "Show all {n}" leads to the one sub-page of the full list (`DeploysScreen.tsx`, the shared windowed list, C4). The
// overview asks the hub for its ten rows alone, and {n} is the hub's `total`; the sub-page reads the whole list. The hub
// counts them in "Waiting for me" (rule E-58); nothing is shown here while there is none or no read answered yet. A new
// `deploy.attention` notification reads them again; a failed read keeps the rows of the last good one, and the full
// list says that it failed, with a way to read again.
import '../../../core/i18n/lazy/home';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { type DeployApproval, type DeployApprovals, loadDeployApprovals } from '../../../core/deploy/attention';
import { DEPLOY_ATTENTION_KIND } from '../../../core/notifications/text';
import { sendErrorCode } from '../../../core/tasks/send';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';

/** One record with the name of its workgroup as the page shows it. */
export interface DeployEntry {
  readonly record: DeployApproval;
  readonly wgName: string;
}

/** The path of the full list of the open deploy requests of an organization. */
export const deploysPath = (org: string): string => `/o/${encodeURIComponent(org)}/deploys`;

export const deployKey = (entry: DeployEntry): string => `${entry.record.target}:${entry.record.request}`;

/** The number of `deploy.attention` rows the store holds: a new one reads the records again. */
function deployNotices(rows: Readonly<Record<string, { readonly kind: string }>>): number {
  let count = 0;
  for (const row of Object.values(rows)) if (row.kind === DEPLOY_ATTENTION_KIND) count += 1;
  return count;
}

/** The read of the signed-in person's records of one organization: `entries` null until a read of that organization
 *  answered; `total` the hub's count of the whole list (null: not read, or past the bound of its count); `error` the code of its newest read while that failed, which keeps the rows of its last good read (a
 *  failure is never an empty answer); `again` reads once more. Another organization starts from nothing: rows of one
 *  organization are never shown as another's. */
export interface DeployRead {
  readonly entries: readonly DeployEntry[] | null;
  readonly total: number | null;
  readonly error: string | null;
  readonly again: () => void;
}

/** What the reads of one organization answered so far. */
interface OrgRead {
  readonly org: string;
  readonly answer: DeployApprovals | null;
  readonly error: string | null;
}

/** The signed-in person's records of the organization with their workgroup names (`DeployRead`): the first ten for an
 *  `overview`, else the full list. */
export function useDeployEntries(org: string, wgName: (wg: string) => string, overview = false): DeployRead {
  const { app } = useAppEnv();
  const notices = useStore((store) => deployNotices(store.notifications.rows), app.store);
  const [reload, setReload] = useState(0);
  const again = useCallback(() => setReload((n) => n + 1), []);
  const [read, setRead] = useState<OrgRead>({ org, answer: null, error: null });
  useEffect(() => {
    let live = true;
    loadDeployApprovals(app.tasks, org, overview).then(
      (found) => live && setRead({ org, answer: found, error: null }),
      // a failure keeps the rows of this organization's last good read, never those of another
      (failure: unknown) =>
        live &&
        setRead((last) => ({
          org,
          answer: last.org === org ? last.answer : null,
          error: sendErrorCode(failure),
        })),
    );
    return () => {
      live = false;
    };
  }, [app, org, overview, notices, reload]);
  // until the first answer for this organization, the state of another one stands for nothing
  const own = read.org === org ? read : null;
  const records: readonly DeployApproval[] | null = own?.answer?.records ?? null;
  const entries = useMemo(
    () => (records === null ? null : records.map((record) => ({ record, wgName: wgName(record.wg) }))),
    [records, wgName],
  );
  return { entries, total: own?.answer?.total ?? null, error: own?.error ?? null, again };
}

/** One open deploy request: its workgroup, since when it waits, until when it is valid and its approval page. */
export function DeployRow({ item }: RowProps<DeployEntry>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
      <span className="min-w-0 text-sm text-gray-900">{t('home.deploys.item', { wg: item.wgName })}</span>
      <TimeLabel at={item.record.since} variant="relative" testId="home.deploys.since" />
      <span className="flex items-center gap-1 text-xs text-gray-600">
        {t('home.deploys.valid')}
        <TimeLabel at={item.record.notAfter} variant="until" testId="home.deploys.until" />
      </span>
      <Link
        className="inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-blue-800 underline md:min-h-8"
        to={item.record.link}
        data-testid="home.deploys.open"
      >
        {t('home.deploys.open')}
      </Link>
    </div>
  );
}

export interface DeployApprovalListProps {
  readonly org: string;
  /** The name of a workgroup as the page shows it. */
  readonly wgName: (wg: string) => string;
  /** Told how many rows it shows (0 until the first read): a list it leads says that nothing waits only without one. */
  readonly onCount?: (count: number) => void;
  readonly testId?: string;
}

export function DeployApprovalList({ org, wgName, onCount, testId = 'home.deploys' }: DeployApprovalListProps) {
  const { t } = useI18n();
  const { entries, total } = useDeployEntries(org, wgName, true);
  const count = entries?.length ?? 0;
  useEffect(() => onCount?.(count), [onCount, count]);
  if (entries === null || entries.length === 0) return null;
  const titleId = `${testId.replace(/\./g, '-')}-title`;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-labelledby={titleId} data-count={entries.length}>
      <h2 id={titleId} className="text-lg font-bold tracking-tight">
        {t('home.deploys.title')}
      </h2>
      {/* no total: the hub counts more than it names, so more than the rows shown */}
      <Overview total={total} more={total === null} allTo={deploysPath(org)} testId={testId}>
        <OverviewList
          items={entries}
          getKey={deployKey}
          Row={DeployRow}
          label={t('home.deploys.title')}
          limit={OVERVIEW_LIMIT}
          testId={`${testId}.list`}
        />
      </Overview>
    </section>
  );
}
