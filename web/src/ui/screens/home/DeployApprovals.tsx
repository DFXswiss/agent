// The open deploy requests that wait for the signed-in person (ADR-849 section 7, `core/deploy/attention.ts`): shown in
// the situation view like a task's decision - on Home above "Waiting for you" and at the head of the list "Needs a
// decision" - each with its workgroup, since when it waits, its expiry and the way to its approval page
// `/deploy/<target>/<request ID>`. The hub counts them in "Waiting for me" (rule E-58); nothing is shown while there is
// none or the read failed (the counters stay the hub's). A new `deploy.attention` notification reads them again.
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { type DeployApproval, loadDeployApprovals } from '../../../core/deploy/attention';
import { DEPLOY_ATTENTION_KIND } from '../../../core/notifications/text';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

export interface DeployApprovalsProps {
  readonly org: string;
  /** The name of a workgroup as the page shows it. */
  readonly wgName: (wg: string) => string;
  readonly testId?: string;
}

/** The number of `deploy.attention` rows the store holds: a new one reads the records again. */
function deployNotices(rows: Readonly<Record<string, { readonly kind: string }>>): number {
  return Object.values(rows).filter((row) => row.kind === DEPLOY_ATTENTION_KIND).length;
}

export function DeployApprovals({ org, wgName, testId = 'home.deploys' }: DeployApprovalsProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const notices = useStore((store) => deployNotices(store.notifications.rows), app.store);
  const [records, setRecords] = useState<readonly DeployApproval[]>([]);
  useEffect(() => {
    let live = true;
    loadDeployApprovals(app.tasks, org).then(
      (found) => live && setRecords(found),
      () => live && setRecords([]),
    );
    return () => {
      live = false;
    };
  }, [app, org, notices]);
  const format = useMemo(
    () => new Intl.DateTimeFormat(locale, { dateStyle: 'short', timeStyle: 'short' }),
    [locale],
  );
  if (records.length === 0) return null;
  const titleId = `${testId.replace(/\./g, '-')}-title`;
  return (
    <section
      className="flex min-w-0 flex-col gap-2 rounded-lg border border-amber-300 bg-amber-50 p-4"
      aria-labelledby={titleId}
      data-testid={testId}
      data-count={records.length}
    >
      <h2 id={titleId} className="text-lg font-bold tracking-tight">
        {t('home.deploys.title')}
      </h2>
      <ul className="flex flex-col gap-2">
        {records.map((record) => (
          <li
            key={`${record.target}:${record.request}`}
            className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1"
            data-testid={`${testId}.item`}
          >
            <span className="min-w-0 text-sm text-gray-900">
              {t('home.deploys.item', {
                wg: wgName(record.wg),
                since: format.format(record.since),
                until: format.format(record.notAfter),
              })}
            </span>
            <Link
              className="inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-blue-800 underline md:min-h-8"
              to={record.link}
              data-testid={`${testId}.open`}
            >
              {t('home.deploys.open')}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
