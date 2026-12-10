// The parts the pages of "Who used how much" share (ADR-103, calm pages ADR-796): the period switch (the running
// 5-hour window, the running week or a chosen span, kept in the address by `useUsagePeriod`), the state of the read
// (loading, a failure with "Reload", an invalid span), the explanations of the figures (closed until asked for) and
// one subscription as a row – its name, the used share of its measured window as a bar, the time to its reset and the
// people who used most of it. The row leads to the page of the subscription, where its people, their tokens and their
// sessions are.
import { Link } from 'react-router-dom';
import { formatPercent } from '../../core/monitoring/units';
import { MAX_DAYS, PERIODS, type SubscriptionUsage } from '../../core/subscriptions/usage';
import { barLevel, topPeople } from '../../core/subscriptions/usage-view';
import { Disclosure } from '../calm/Disclosure';
import { NameWithId } from '../calm/NameWithId';
import { TimeLabel } from '../calm/TimeLabel';
import type { Tone } from '../calm/tone';
import { UsageBar } from '../calm/UsageBar';
import type { RowProps } from '../lists/WindowedList';
import { useReason } from '../settings/sections/github/reason';
import { useTexts } from './texts';
import type { UsageNames, UsagePeriodState, UsageState } from './useUsage';
import '../../core/i18n/lazy/subusage';

/** The people a row names; the rest is a count. */
export const PEOPLE_SHOWN = 3;

/** The colour of a bar of the used share, by what is left (`barLevel`): a colour only, the page names no level. */
export const BAR_TONE: Readonly<Record<'ok' | 'warn' | 'low', Tone>> = { ok: 'neutral', warn: 'warn', low: 'bad' };

/** The period switch and, for a chosen span, its two days; an invalid span says so (nothing is read for it). */
export function PeriodSwitch({ state, invalid }: { readonly state: UsagePeriodState; readonly invalid: boolean }) {
  const { t } = useTexts();
  const { period, range } = state;
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="subusage.period" data-period={period}>
      <fieldset className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <legend className="text-xs text-gray-600">{t('subusage.period')}</legend>
        {PERIODS.map((value) => (
          <label key={value} className="flex min-h-11 items-center gap-2">
            <input
              type="radio"
              name="subusage-period"
              value={value}
              checked={period === value}
              onChange={() => state.setPeriod(value)}
              className="h-4 w-4"
              data-testid={`subusage.period.${value}`}
            />
            {t(`subusage.period.${value}`)}
          </label>
        ))}
      </fieldset>
      {period === 'range' && (
        <div className="flex min-w-0 flex-wrap gap-x-4 gap-y-1">
          <label className="flex min-h-11 items-center gap-2">
            {t('subusage.from')}
            <input
              type="date"
              value={range.from}
              onChange={(event) => state.setRange({ ...range, from: event.target.value })}
              className="min-h-11 min-w-0 rounded border border-gray-400 px-2"
              data-testid="subusage.from"
            />
          </label>
          <label className="flex min-h-11 items-center gap-2">
            {t('subusage.to')}
            <input
              type="date"
              value={range.to}
              onChange={(event) => state.setRange({ ...range, to: event.target.value })}
              className="min-h-11 min-w-0 rounded border border-gray-400 px-2"
              data-testid="subusage.to"
            />
          </label>
        </div>
      )}
      {invalid && (
        <p role="alert" data-testid="subusage.range-invalid">
          {t('subusage.range.invalid', { days: MAX_DAYS })}
        </p>
      )}
    </div>
  );
}

/** While the usage is not there: a failed read with its reason and "Reload", else "Loading"; nothing once it is read
 *  and nothing for an invalid span (the period switch says that). */
export function UsageStatus({ usage }: { readonly usage: UsageState }) {
  const { t } = useTexts();
  const reason = useReason();
  if (usage.invalid) return null;
  if (usage.error !== null)
    return (
      <p role="alert" data-testid="subusage.load-failed" data-code={usage.error}>
        {t('subusage.load-failed', { reason: reason(usage.error) })}{' '}
        <button type="button" className="min-h-11 underline" onClick={usage.reload} data-testid="subusage.reload">
          {t('subusage.reload')}
        </button>
      </p>
    );
  if (usage.answer === null) return <p data-testid="subusage.loading">{t('subusage.loading')}</p>;
  return null;
}

/** What the figures mean, closed until asked for (`?explain=1` opens it): the share of the quota is an estimate (or,
 *  for a chosen span, that no quota is measured), what "tokens in total" adds up, why a subscription has no reading,
 *  and the command of the agent tool that lists the same figures. */
export function UsageExplain({ range }: { readonly range: boolean }) {
  const { t } = useTexts();
  return (
    <Disclosure summary={t('subusage.explain')} urlKey="explain" testId="subusage.explain">
      <div className="flex min-w-0 flex-col gap-2 text-sm text-gray-700">
        <p role="note" data-testid="subusage.estimate-note">
          {range ? t('subusage.measured.range') : t('subusage.estimate.note')}
        </p>
        <p data-testid="subusage.explain.total">{t('subusage.explain.total')}</p>
        <p data-testid="subusage.explain.unmeasured">{t('subusage.measured.none')}</p>
        <p data-testid="subusage.explain.tool">{t('subusage.explain.tool')}</p>
      </div>
    </Disclosure>
  );
}

/** One subscription of a list of "Who used how much". */
export interface UsageItem {
  readonly usage: SubscriptionUsage;
  /** Its name and whether it is a further subscription of another owner (named by a sentence, its ID on demand). */
  readonly name: string;
  readonly shared: boolean;
  /** The people who used most of it, by name, and how many more there are. */
  readonly people: readonly { readonly id: string; readonly name: string; readonly share: number }[];
  readonly more: number;
  /** Its page. */
  readonly to: string;
  /** The clock of the page. */
  readonly now: number;
}

/** The items of a list from the hub's subscriptions, in the order given. */
export function usageItems(
  list: readonly SubscriptionUsage[],
  names: UsageNames,
  query: string,
  now: number,
): UsageItem[] {
  return list.map((usage) => {
    const { shown, more } = topPeople(usage, PEOPLE_SHOWN);
    return {
      usage,
      name: names.title(usage),
      shared: names.shared(usage),
      people: shown.map((person) => ({
        id: person.userId,
        name: names.person(person.userId, usage),
        share: person.tokenShare,
      })),
      more,
      to: `/subscriptions/usage/${encodeURIComponent(usage.subscriptionId)}${query}`,
      now,
    };
  });
}

export const usageKey = (item: UsageItem): string => item.usage.subscriptionId;

export const usageAttributes = (item: UsageItem) => ({
  'data-key': item.usage.subscriptionId,
  'data-own': item.usage.own ? 'yes' : 'no',
  'data-used': item.usage.people.length > 0 ? 'yes' : 'no',
});

/** The same for a row of the landing page: from `md` a row is one line as high as its link (a full touch target), so
 *  the list needs little space of its own above and below it and ten rows fit the height of a calm page. Its people
 *  take at most two lines (`data-lines`, read by the row through `group`): three long names with their shares are
 *  three or four lines, which made ten rows longer than a calm page once the names of the organization were known.
 *  A longer text is cut with an ellipsis and stands in full in the `title`, on the full list and on the page of the
 *  subscription. */
export const usageOverviewAttributes = (item: UsageItem) => ({
  ...usageAttributes(item),
  'data-lines': 'two',
  className: 'group md:py-0.5',
});

/** The text a search of the full list matches: the name and the people of the row. */
export const usageText = (item: UsageItem): string =>
  [item.name, ...item.people.map((person) => person.name)].join(' ');

const LINK = 'inline-flex min-h-11 min-w-0 items-center font-medium text-blue-800 underline [overflow-wrap:anywhere]';

/** The row (module comment): stacked on a phone, four columns from `md`. */
export function UsageRow({ item }: RowProps<UsageItem>) {
  const { t, locale } = useTexts();
  const { usage, name } = item;
  const link = (
    <Link className={LINK} to={item.to} data-testid="subusage.row.link">
      {name}
    </Link>
  );
  // who used it, the largest share first; the landing page cuts it after two lines (`usageOverviewAttributes`)
  const people =
    item.people.length === 0
      ? t('subusage.row.unused')
      : [
          ...item.people.map((person) =>
            t('subusage.row.person', { name: person.name, share: formatPercent(person.share, locale) }),
          ),
          ...(item.more > 0 ? [t('subusage.row.more', { count: item.more })] : []),
        ].join(', ');
  return (
    <div
      className="grid min-w-0 grid-cols-1 items-center gap-x-4 md:grid-cols-[minmax(0,4fr)_minmax(9rem,3fr)_minmax(0,2fr)_minmax(0,4fr)]"
      data-testid="subusage.row"
    >
      <span className="flex min-w-0 flex-wrap items-center gap-x-2">
        {item.shared ? (
          <NameWithId name={name} id={usage.subscriptionId} testId="subusage.row.name">
            {link}
          </NameWithId>
        ) : (
          link
        )}
        {/* another owner's outside the workspace: the user's own use only (ADR-896 section 4) */}
        {!usage.own && !usage.workspace && (
          <span className="text-xs text-gray-600" data-testid="subusage.row.foreign">
            {t('subusage.row.foreign')}
          </span>
        )}
      </span>
      {usage.measured === null ? (
        <span className="text-sm text-gray-600" data-testid="subusage.row.unmeasured">
          {t('subusage.row.unmeasured')}
        </span>
      ) : (
        <UsageBar
          share={usage.measured.usedPercent / 100}
          label={t('subusage.row.bar', { name })}
          tone={BAR_TONE[barLevel(usage.measured.usedPercent)]}
          testId="subusage.row.used"
        />
      )}
      <span className="min-w-0 text-sm text-gray-700" data-testid="subusage.row.reset">
        {usage.measured !== null && (
          <>
            {t('subusage.row.reset')} <TimeLabel at={usage.measured.resetsAt} variant="until" now={item.now} />
          </>
        )}
      </span>
      <span
        className="min-w-0 text-sm text-gray-700 [overflow-wrap:anywhere] group-data-[lines=two]:line-clamp-2"
        title={people}
        data-testid="subusage.row.people"
      >
        {people}
      </span>
    </div>
  );
}
