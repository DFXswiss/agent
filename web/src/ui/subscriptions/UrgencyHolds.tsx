// The line of the pause by urgency on "My subscriptions" (ADR-1148 section 7.3): how many tasks the rule holds now, per
// organization of the user that holds any, as the hub counts and orders them (`urgency_holds` of the summary, most held
// first, `core/urgency/hold.ts`), each a link to the paused tasks of that organization (the start page with its tile
// "Paused", `?show=paused`, the one place of that list, rule E-61; it also holds the tasks that wait for model quota,
// the hub's situation `paused`), and the thresholds. The line names at most `OVERVIEW_LIMIT` (10) organizations (calm
// pages, ADR-796 C3); with more, "Show all {n}" below it opens every one in place (a disclosure of the calm building
// blocks, C6) – the list is the summary's, so it has no sub-page of its own. The hub gives no total over the
// organizations, so none is shown (the client adds nothing up, owner rule 2026-12-10). Nothing is shown while the
// feature `urgency_quota_pause` is off or the hub names no holds; with no organization that holds a task the line says
// "none".
import '../../core/i18n/lazy/calm';
import { Fragment } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { OrgHolds, UrgencyHolds } from '../../core/urgency/hold';
import { urgencyQuotaPauseOn } from '../../core/work/features';
import { Disclosure } from '../calm/Disclosure';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useDirectories } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { useTexts } from './texts';

/** The counts per organization, each a link to its paused tasks. */
function Orgs({ orgs }: { readonly orgs: readonly OrgHolds[] }) {
  const { t, locale } = useTexts();
  const directories = useDirectories(orgs.map((org) => org.orgId));
  return (
    <>
      {orgs.map((org, index) => (
        <Fragment key={org.orgId}>
          {index > 0 && ' · '}
          <Link
            className="text-blue-800 underline"
            to={`/o/${encodeURIComponent(org.orgId)}?show=paused`}
            data-testid="subscriptions.urgency.org"
            data-org={org.orgId}
            data-held={org.held}
          >
            {t('subscriptions.urgency.org', {
              org: directories.get(org.orgId)?.orgName ?? t('attention.overview.org.unnamed'),
              n: formatNumber(org.held, locale),
            })}
          </Link>
        </Fragment>
      ))}
    </>
  );
}

export function UrgencyHoldsLine({ holds }: { readonly holds: UrgencyHolds | null }) {
  const { app } = useAppEnv();
  const { t, locale, percent } = useTexts();
  const on = useStore(urgencyQuotaPauseOn, app.store);
  if (!on || holds === null) return null;
  const { low, normal, high } = holds.thresholds;
  const { orgs } = holds;
  return (
    <>
      <p className="text-sm text-gray-700" data-testid="subscriptions.urgency">
        {t('subscriptions.urgency.held')}{' '}
        {orgs.length === 0 ? t('subscriptions.urgency.none') : <Orgs orgs={orgs.slice(0, OVERVIEW_LIMIT)} />}
        {' – '}
        {t('subscriptions.urgency.thresholds', { low: percent(low), normal: percent(normal), high: percent(high) })}
      </p>
      {orgs.length > OVERVIEW_LIMIT && (
        <Disclosure
          summary={t('calm.overview.show-all', { count: formatNumber(orgs.length, locale) })}
          testId="subscriptions.urgency.all"
        >
          <p className="text-sm text-gray-700">
            <Orgs orgs={orgs} />
          </p>
        </Disclosure>
      )}
    </>
  );
}
