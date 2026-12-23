// The overview "Who used how much", the page `/subscriptions/usage` of the category "AI subscriptions" (ADR-103,
// `core/subscriptions/usage.ts`, `SubscriptionUsageScreen`; its heading `UsageHeader` is the page's own), as a calm
// page (ADR-796). The owner's decision of 2026-12-11: the page answers which person consumed how much of the quota; from
// which subscription is a detail. So: the period switch (the running 5-hour window, the running week or a chosen span),
// then the figures of the people (rule E-58: the hub's numbers) – how many people used something, how much they consumed
// together in percent of one subscription's quota (the tokens for a chosen span, which measures no quota) and who
// consumed most –, the one sentence that explains the unit, then the ten people who consumed most, one row each
// (`PersonOverallRow`: name, share of everybody's consumption as a bar, the consumption, tokens and sessions; the
// subscriptions the person used closed until asked for). "Show all {n}" leads to the full list of the people
// (`/subscriptions/usage/people`); the view per subscription stays one secondary link ("By subscription",
// `/subscriptions/usage/all`), and so do the unused subscriptions (that list filtered by them). The explanations are
// closed until asked for. Below, what the usage through DFX access is, with the link to the page "Credit and usage" of
// the organization, where it is shown per person (ADR-083, ADR-642). Numbers only, no content.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { formatPercent } from '../../core/monitoring/units';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { formatTokens } from '../../core/subscriptions/usage';
import { usageCounts } from '../../core/subscriptions/usage-view';
import { Disclosure } from '../calm/Disclosure';
import { Info, InfoRow } from '../calm/Info';
import { PAGE_TITLE } from '../calm/Page';
import { type Figure, Overview, OverviewList } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { useTexts } from './texts';
import { PeriodSwitch, UsageExplain, UsageStatus } from './UsageParts';
import {
  personItems,
  personOverallAttributes,
  type PersonOverallItem,
  personOverallKey,
  PersonOverallRow,
} from './UsagePersons';
import { useUsage, useUsageNames, useUsagePeriod } from './useUsage';
import '../../core/i18n/lazy/subusage';

/** The usage through DFX access: one place only, "Credit and usage" of the organization (rule E-61, ADR-642) – here
 *  the sentence what it is and the link to it (until ADR-642 its table per person was repeated here). */
function DfxAccess({ org }: { readonly org: string | null }) {
  const { t } = useTexts();
  return (
    <section className="flex min-w-0 flex-col gap-1" data-testid="subusage.dfx">
      <h2 className="font-semibold">{t('subusage.dfx.title')}</h2>
      <p className="text-sm text-gray-700">{t('subusage.dfx.intro')}</p>
      {org === null ? (
        <p className="text-sm text-gray-700">{t('subusage.dfx.none')}</p>
      ) : (
        <Link
          className="flex min-h-11 items-center self-start text-sm text-blue-800 underline"
          to={`/o/${encodeURIComponent(org)}/billing`}
          data-testid="subusage.dfx.link"
        >
          {t('subusage.dfx.link')}
        </Link>
      )}
    </section>
  );
}

/** The ID of the heading of the page that names this overview (`UsageHeader`). */
export const USAGE_TITLE_ID = 'subusage-title';

/** The heading and the explanation of "Who used how much": the page's own, shown also while it loads. */
export function UsageHeader() {
  const { t } = useTexts();
  return (
    // the design's head: the heading alone, no sentence below it
    <header className="flex min-w-0 flex-wrap items-center gap-4 md:-mb-2">
      <InfoRow
        info={
          <Info topic={t('subusage.title')} testId="subusage.info">
            {t('subusage.intro')}
          </Info>
        }
      >
        <h1 id={USAGE_TITLE_ID} className={PAGE_TITLE}>
          {t('subusage.title')}
        </h1>
      </InfoRow>
    </header>
  );
}

/** The one sentence that explains the unit of the people's consumption (for a chosen span: that it is tokens). */
export function UnitNote({ range }: { readonly range: boolean }) {
  const { t } = useTexts();
  return (
    <p className="text-sm text-gray-700" data-testid="subusage.unit">
      {range ? t('subusage.unit.range') : t('subusage.unit')}
    </p>
  );
}

const NO_ITEMS: readonly PersonOverallItem[] = [];
/** The people the landing page shows (ADR-796 C2, C3): with ten rows of the long display names of the volume data set
 *  the page measured 1 390 px on the desktop, over its 1 385; every person is on the full list one link away ("Show all
 *  {n}"). */
export const PEOPLE_SHOWN = 8;
const SECONDARY = 'inline-flex min-h-11 items-center self-start text-sm text-blue-800 underline';

export function UsageOverview({ rows }: { readonly rows: readonly SubscriptionRow[] }) {
  const { app } = useAppEnv();
  const { t, locale } = useTexts();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const state = useUsagePeriod();
  const usage = useUsage(state.period, state.range);
  const names = useUsageNames(rows);
  const answer = usage.invalid ? null : usage.answer;
  const range = state.period === 'range';
  const items = useMemo(
    () => (answer === null ? NO_ITEMS : personItems(answer.people, answer.subscriptions, names, state.query, range)),
    [answer, names, state.query, range],
  );
  const counts = usageCounts(answer?.subscriptions ?? []);
  const total = answer?.peopleTotal ?? null;
  const count = (value: number) => formatNumber(value, locale);
  const top = items[0];
  const figures: Figure[] =
    total === null
      ? []
      : [
          { id: 'people', label: t('subusage.figure.people'), value: count(total.people) },
          {
            id: 'consumed',
            label: range ? t('subusage.figure.tokens') : t('subusage.figure.consumed'),
            value: range
              ? formatTokens(total.tokens, locale)
              : total.quotaPercent === null
                ? '–'
                : formatPercent(total.quotaPercent / 100, locale),
          },
          // the first person of the hub's order is who consumed most
          { id: 'top', label: t('subusage.figure.top'), value: top === undefined ? '–' : top.name },
        ];
  const people = `/subscriptions/usage/people${state.query}`;
  const bySubscription = `/subscriptions/usage/all${state.query}`;
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="subusage.section" aria-labelledby={USAGE_TITLE_ID}>
      <PeriodSwitch state={state} invalid={usage.invalid} />
      <UsageStatus usage={usage} />
      {answer !== null && items.length === 0 && (
        <p className="text-gray-700" data-testid="subusage.empty">
          {t('subusage.empty')}
        </p>
      )}
      {answer !== null && items.length > 0 && (
        <Overview
          figures={figures}
          total={items.length}
          limit={PEOPLE_SHOWN}
          allTo={people}
          testId="subusage.overview"
        >
          {/* the people as a collapsible section with its lock (`calm/Disclosure.tsx`): open, as the page is about
              them (the owner's decision of 2026-12-11), the figures and "Show all" in sight while closed; the usage
              carries no warning, so nothing reopens it by itself */}
          <Disclosure
            summary={t('subusage.people.list')}
            heading={2}
            defaultOpen
            lockId="subscriptions.usage.people"
            testId="subusage.people"
          >
            <div className="flex min-w-0 flex-col gap-4">
              <UnitNote range={range} />
              <OverviewList
                items={items}
                getKey={personOverallKey}
                Row={PersonOverallRow}
                limit={PEOPLE_SHOWN}
                label={t('subusage.people.list')}
                rowAttributes={personOverallAttributes}
                testId="subusage.list"
              />
            </div>
          </Disclosure>
        </Overview>
      )}
      {answer !== null && answer.subscriptions.length > 0 && (
        <div className="flex min-w-0 flex-wrap gap-x-6" data-testid="subusage.secondary">
          <Link className={SECONDARY} to={bySubscription} data-testid="subusage.by-subscription">
            {t('subusage.by-subscription')}
          </Link>
          {counts.unused > 0 && (
            <Link
              className={SECONDARY}
              to={`/subscriptions/usage/all${state.query === '' ? '?' : `${state.query}&`}use=unused`}
              data-testid="subusage.overview.remainder"
            >
              {counts.unused === 1
                ? t('subusage.unused.one')
                : t('subusage.unused.many', { count: count(counts.unused) })}
            </Link>
          )}
        </div>
      )}
      <UsageExplain range={range} />
      <DfxAccess org={org} />
    </section>
  );
}
