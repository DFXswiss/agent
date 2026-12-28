// The facts of the pause by urgency in the card "Model availability" of "My subscriptions" (ADR-1148 section 7.3): how many tasks the rule holds now, per
// organization of the user that holds any, as the hub counts and orders them (`urgency_holds` of the summary, most held
// first, `core/urgency/hold.ts`), each a link to the paused tasks of that organization (the start page with its tile
// "Paused", `?show=paused`, the one place of that list, rule E-61; it also holds the tasks that wait for model quota,
// the hub's situation `paused`), and the thresholds. The line names and loads at most `OVERVIEW_LIMIT` (10)
// organizations (calm pages, ADR-796 C3; `holds` of the summary); with more, "Show all {n}" below it leads to their
// list page (`/subscriptions/paused`, `UrgencyHoldsScreen.tsx`). The hub gives no total of the held tasks over the organizations, so none is shown (the
// client adds nothing up, owner rule 2026-12-10). Nothing is shown while the feature `urgency_quota_pause` is off or the
// hub names no holds; with no organization that holds a task the line says "none".
import { Fragment } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { OrgHolds, UrgencyHolds } from '../../core/urgency/hold';
import { urgencyQuotaPauseOn } from '../../core/work/features';
import { Info, InfoRow } from '../calm/Info';
import { Overview, OVERVIEW_LIMIT } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useDirectories } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { useTexts } from './texts';

/** The list page of every organization that holds a task. */
export const PAUSED_PATH = '/subscriptions/paused';

/** The count of one organization, a link to its paused tasks. */
export function OrgHoldsLink({ org, name }: { readonly org: OrgHolds; readonly name: string }) {
  const { t, locale } = useTexts();
  return (
    <Link
      className="text-blue-800 underline"
      to={`/o/${encodeURIComponent(org.orgId)}?show=paused`}
      data-testid="subscriptions.urgency.org"
      data-org={org.orgId}
      data-held={org.held}
    >
      {t('subscriptions.urgency.org', { org: name, n: formatNumber(org.held, locale) })}
    </Link>
  );
}

/** The counts per organization. */
function Orgs({ orgs }: { readonly orgs: readonly OrgHolds[] }) {
  const { t } = useTexts();
  const directories = useDirectories(orgs.map((org) => org.orgId));
  return (
    <>
      {orgs.map((org, index) => (
        <Fragment key={org.orgId}>
          {index > 0 && ' · '}
          <OrgHoldsLink org={org} name={directories.get(org.orgId)?.orgName ?? t('attention.overview.org.unnamed')} />
        </Fragment>
      ))}
    </>
  );
}

export function UrgencyHoldsLine({ holds }: { readonly holds: UrgencyHolds | null }) {
  const { app } = useAppEnv();
  const { t, percent } = useTexts();
  const on = useStore(urgencyQuotaPauseOn, app.store);
  if (!on || holds === null) return null;
  const { low, normal, high } = holds.thresholds;
  const { orgs, total } = holds;
  // two facts of the card "Model availability" (the DFX Work design: no paragraph), the held tasks per organization
  // and the thresholds of the pause
  return (
    <dl
      className="grid min-w-0 grid-cols-1 gap-x-6 gap-y-2 text-sm md:grid-cols-[160px_minmax(0,1fr)]"
      data-testid="subscriptions.urgency"
    >
      <dt className="text-gray-600">
        <InfoRow
          info={
            <Info topic={t('subscriptions.urgency.label')} testId="subscriptions.urgency.info">
              {t('subscriptions.urgency.held')}
            </Info>
          }
        >
          <span>{t('subscriptions.urgency.label')}</span>
        </InfoRow>
      </dt>
      <dd className="min-w-0 text-gray-900" data-testid="subscriptions.urgency.orgs">
        {/* an older hub names every organization and not their number */}
        <Overview total={total ?? orgs.length} allTo={PAUSED_PATH} testId="subscriptions.urgency.first">
          <span>
            {orgs.length === 0 ? t('subscriptions.urgency.none') : <Orgs orgs={orgs.slice(0, OVERVIEW_LIMIT)} />}
          </span>
        </Overview>
      </dd>
      <dt className="text-gray-600">{t('subscriptions.urgency.thresholds.label')}</dt>
      <dd className="min-w-0 text-gray-900" data-testid="subscriptions.urgency.thresholds">
        {t('subscriptions.urgency.thresholds', { low: percent(low), normal: percent(normal), high: percent(high) })}
      </dd>
    </dl>
  );
}
