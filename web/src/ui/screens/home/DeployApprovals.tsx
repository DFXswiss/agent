// The open deploy requests that wait for the signed-in person (ADR-849 section 7, `core/deploy/attention.ts`): the reads
// and the row of their one list (`DeploysScreen.tsx`, `/o/:org/deploys`, the shared windowed list, C4), and the two ways
// to it with the hub's number. On Home that is the first tile of the page (`DeployTile`, ADR-3861), shown always, also
// with 0; above the lists "Needs a decision" and "Waiting for me", which read on while scrolling, one link, shown while
// there is one (`DeployApprovalsLink`). Both read the smallest page alone. A row of the list names the workgroup, since
// when the request waits and until when it is valid (`TimeLabel`, C7) and the way to its approval page
// `/deploy/<target>/<request ID>`. The hub counts the requests in "Waiting for me" (rule E-58). A new `deploy.attention`
// notification reads them again; a failed read keeps what the last good one said, and the tile and the full list say that
// it failed, with a way to read again.
// The web holds no fact whether the person may approve deploys (the hub decides it per request and workgroup), so the tile
// does not ask for it: somebody who may approve none reads 0.
import '../../../core/i18n/lazy/calm';
import '../../../core/i18n/lazy/home';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  type DeployApproval,
  type DeployApprovals,
  DEPLOYS_COUNTED,
  loadDeployApprovals,
  reloadDeployApprovals,
} from '../../../core/deploy/attention';
import { formatNumber } from '../../../core/i18n';
import { DEPLOY_ATTENTION_KIND } from '../../../core/notifications/text';
import { sendErrorCode } from '../../../core/tasks/send';
import { ReadState } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { SummaryTile } from './SummaryTile';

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
 *  answered, then its rows from the first one on; `total` the hub's number of all of them; `error` the code of its
 *  newest read while that failed, which keeps the rows of its last good read (a failure is never an empty answer);
 *  `again` reads once more; `more` whether the hub has a further page, which `further` reads (`loading` meanwhile).
 *  Another organization starts from nothing: rows of one organization are never shown as another's. */
export interface DeployRead {
  readonly entries: readonly DeployEntry[] | null;
  readonly total: number;
  readonly error: string | null;
  readonly loading: boolean;
  readonly more: boolean;
  readonly again: () => void;
  readonly further: () => void;
}

/** What the reads of one organization answered so far. */
interface OrgRead {
  readonly org: string;
  readonly page: DeployApprovals | null;
  readonly error: string | null;
  readonly loading: boolean;
}

/** The signed-in person's records of the organization with their workgroup names (`DeployRead`), `limit` per page. */
export function useDeployEntries(org: string, wgName: (wg: string) => string, limit: number): DeployRead {
  const { app } = useAppEnv();
  const notices = useStore((store) => deployNotices(store.notifications.rows), app.store);
  const [reload, setReload] = useState(0);
  const again = useCallback(() => setReload((n) => n + 1), []);
  const [read, setRead] = useState<OrgRead>({ org, page: null, error: null, loading: false });
  // the newest read alone counts, and the rows it stands on: a read from the start leaves a further page behind
  const newest = useRef(0);
  const held = useRef<{ readonly org: string; readonly page: DeployApprovals } | null>(null);
  const start = useCallback(
    (page: Promise<DeployApprovals>) => {
      newest.current += 1;
      const own = newest.current;
      page.then(
        (found) => {
          if (newest.current !== own) return;
          held.current = { org, page: found };
          setRead({ org, page: found, error: null, loading: false });
        },
        // a failure keeps the rows of this organization's last good read, never those of another
        (failure: unknown) => {
          if (newest.current !== own) return;
          const page = held.current?.org === org ? held.current.page : null;
          setRead({ org, page, error: sendErrorCode(failure), loading: false });
        },
      );
    },
    [org],
  );
  useEffect(() => {
    // a list that was read on is read again to where it stands
    const rows = held.current?.org === org ? held.current.page.records.length : 0;
    start(reloadDeployApprovals(app.tasks, org, limit, rows));
    return () => {
      newest.current += 1;
    };
  }, [app, org, limit, start, notices, reload]);
  // until the first answer for this organization, the state of another one stands for nothing
  const own = read.org === org ? read : null;
  const page = own?.page ?? null;
  const further = useCallback(() => {
    const last = held.current;
    if (last === null || last.org !== org || last.page.next === null) return;
    setRead({ org, page: last.page, error: null, loading: true });
    start(
      loadDeployApprovals(app.tasks, org, limit, last.page.next).then((next) => ({
        ...next,
        records: [...last.page.records, ...next.records],
      })),
    );
  }, [app, org, limit, start]);
  const entries = useMemo(
    () => (page === null ? null : page.records.map((record) => ({ record, wgName: wgName(record.wg) }))),
    [page, wgName],
  );
  return {
    entries,
    total: page?.total ?? 0,
    error: own?.error ?? null,
    loading: own?.loading ?? false,
    more: page !== null && page.next !== null,
    again,
    further,
  };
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

const NO_NAME = (): string => '';

/** The hub's number of the open deploy requests in words: it counts them only up to its bound. */
function useDeployNumber(): (total: number) => string {
  const { t, locale } = useI18n();
  return (total) =>
    total > DEPLOYS_COUNTED
      ? t('calm.list.over', { count: formatNumber(DEPLOYS_COUNTED, locale) })
      : formatNumber(total, locale);
}

/** The first tile of the start page: how many open deploy requests wait for the signed-in person, the link to their
 *  list. It keeps its place whatever the number is: 0 while none waits, a dash until the first answer; a failed read says
 *  so below it with "Reload", beside the last good number or a dash, so nobody takes a failure for "nothing waits". */
export function DeployTile({ org }: { readonly org: string }) {
  const { t } = useI18n();
  // only the number is shown: the smallest page the hub answers names it as well
  const { entries, total, error, again } = useDeployEntries(org, NO_NAME, 1);
  const number = useDeployNumber();
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="home.deploys.first">
      <SummaryTile
        label={t('home.deploys.title')}
        count={entries === null ? null : total}
        text={number(total)}
        to={deploysPath(org)}
        testId="home.deploys"
      />
      {error !== null && (
        <ReadState
          read={{ answer: entries, error, reload: again }}
          failed="home.deploys.failed"
          loading="home.deploys.loading"
          testId="home.deploys"
        />
      )}
    </div>
  );
}

/** The way to the open deploy requests that wait for the signed-in person, with the hub's number of them, on a page that
 *  shows another list as a whole; nothing while there is none or no read answered yet. */
export function DeployApprovalsLink({ org, testId }: { readonly org: string; readonly testId: string }) {
  const { t } = useI18n();
  // only the number is shown: the smallest page the hub answers names it as well
  const { total } = useDeployEntries(org, NO_NAME, 1);
  const number = useDeployNumber();
  if (total === 0) return null;
  const count = number(total);
  return (
    <Link
      className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
      to={deploysPath(org)}
      data-testid={testId}
      data-total={total}
    >
      {t('home.deploys.link', { count })}
    </Link>
  );
}
