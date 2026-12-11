// The overview "Who used how much", the page `/subscriptions/usage` of the category "AI subscriptions" (ADR-103,
// `core/subscriptions/usage.ts`, `SubscriptionUsageScreen`; its heading `UsageHeader` is the page's own), as a calm
// page (ADR-796): the period switch (the running 5-hour window, the running week or a chosen span), then the figures
// that answer the page's question – how many subscriptions the hub lists, how many of them are in use and unused
// (rule E-58: numbers of the hub's rows, no level of the page's own) –, then the ten fullest subscriptions that were used, one row each (`UsageRow`: name, used share, time to
// the reset, the people who used most of it). "Show all {n}" leads to the full list (`/subscriptions/usage/all`), the
// unused subscriptions are one line that leads to that list filtered by them, and a row leads to the page of its
// subscription, where its people, their tokens (input, output, cache read, cache write, total) and their sessions
// are. The owner sees every person on their subscriptions, a member of a workspace every person of the member's
// organizations on the workspace's (ADR-896); another person's subscription outside the workspace the user used is a
// row with the user's own use only, marked as such. The explanations (the share of the quota is an estimate, what the total
// adds up, why a subscription has no reading, the command of the agent tool) are closed until asked for. Below, what
// the usage through DFX access is, with the link to the page "Credit and usage" of the organization, where it is
// shown per person (ADR-083, ADR-642). Numbers only, no content.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { byFullest, isUsed, usageCounts } from '../../core/subscriptions/usage-view';
import { type Figure, Overview, OverviewList } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { useTexts } from './texts';
import {
  PeriodSwitch,
  UsageExplain,
  type UsageItem,
  usageItems,
  usageKey,
  usageOverviewAttributes,
  UsageRow,
  UsageStatus,
} from './UsageParts';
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
    <header className="flex flex-col gap-1">
      <h1 id={USAGE_TITLE_ID} className="text-2xl font-semibold">
        {t('subusage.title')}
      </h1>
      <p className="text-sm text-gray-700">{t('subusage.intro')}</p>
    </header>
  );
}

const NO_ITEMS: readonly UsageItem[] = [];

export function UsageOverview({ rows, now }: { readonly rows: readonly SubscriptionRow[]; readonly now: number }) {
  const { app } = useAppEnv();
  const { t, locale } = useTexts();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const state = useUsagePeriod();
  const usage = useUsage(state.period, state.range);
  const names = useUsageNames(rows);
  const list = usage.invalid ? null : (usage.answer?.subscriptions ?? null);
  // the subscriptions somebody used, the fullest first; the unused ones are one line below
  const items = useMemo(
    () => (list === null ? NO_ITEMS : usageItems(list.filter(isUsed).sort(byFullest), names, state.query, now)),
    [list, names, state.query, now],
  );
  const counts = usageCounts(list ?? []);
  const count = (value: number) => formatNumber(value, locale);
  const measured = state.period !== 'range';
  const all = `/subscriptions/usage/all${state.query}`;
  const figures: Figure[] = [
    { id: 'all', label: t('subusage.figure.all'), value: count(counts.all) },
    // rule E-58: the hub delivers no state "full" or "nearly full", so the page counts none; the bars of the rows and
    // their order (the fullest first, by the hub's measured share) carry it
    { id: 'used', label: t('subusage.figure.used'), value: count(counts.used) },
    { id: 'unused', label: t('subusage.figure.unused'), value: count(counts.unused) },
    // the period is no figure: the switch directly above says it
  ];
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="subusage.section" aria-labelledby={USAGE_TITLE_ID}>
      <PeriodSwitch state={state} invalid={usage.invalid} />
      <UsageStatus usage={usage} />
      {list !== null && list.length === 0 && (
        <p className="text-gray-700" data-testid="subusage.empty">
          {t('subusage.empty')}
        </p>
      )}
      {list !== null && list.length > 0 && (
        <Overview
          figures={figures}
          total={list.length}
          allTo={all}
          testId="subusage.overview"
          {...(counts.unused > 0 && {
            remainder: {
              label:
                counts.unused === 1
                  ? t('subusage.unused.one')
                  : t('subusage.unused.many', { count: count(counts.unused) }),
              to: `/subscriptions/usage/all${state.query === '' ? '?' : `${state.query}&`}use=unused`,
            },
          })}
        >
          {items.length === 0 ? (
            <p className="text-sm text-gray-700" data-testid="subusage.none">
              {t('subusage.none')}
            </p>
          ) : (
            <OverviewList
              items={items}
              getKey={usageKey}
              Row={UsageRow}
              label={t('subusage.list')}
              rowAttributes={usageOverviewAttributes}
              testId="subusage.list"
            />
          )}
        </Overview>
      )}
      <UsageExplain range={!measured} />
      <DfxAccess org={org} />
    </section>
  );
}
