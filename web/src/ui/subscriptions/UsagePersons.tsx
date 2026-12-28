// The people of "Who used how much" (`/subscriptions/usage` and its full list `/subscriptions/usage/people`; the owner's
// decision of 2026-12-11: "ich will wissen welcher mitarbeiter wieviel kontigent verbraucht hat, von welchem abo er es
// verbraucht hat ist absolutes detail"): one row per person – a member, a colleague of the workspace or an agent, each
// named by the organization's member list ("Agent of …" for an agent) – in the hub's order, the most consumed first.
// A row shows the name, the person's share of everybody's consumption as a bar (of everybody's tokens for a chosen
// span, which measures no quota), the consumption in percent of one subscription's quota and, quieter, the tokens and
// sessions. Which subscriptions the person used is the detail: closed until asked for, then each subscription with its
// provider, the person's estimated share of its quota and of its tokens, leading to its page - the first ten, and with
// more of them the link with the hub's number to the view per subscription, filtered by the person. Every figure is
// the hub's (rule of 2026-12-10: nothing is computed in the browser); the page only formats it.
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import { formatPercent } from '../../core/monitoring/units';
import { PREVIEW } from '../../core/org/pages';
import { providerName } from '../../core/subscriptions/subscriptions';
import { formatTokens, type PersonOverall } from '../../core/subscriptions/usage';
import { Disclosure } from '../calm/Disclosure';
import { Overview } from '../calm/Overview';
import { UsageBar } from '../calm/UsageBar';
import type { RowProps } from '../lists/WindowedList';
import { useTexts } from './texts';
import type { UsageNames } from './useUsage';
import '../../core/i18n/lazy/subusage';

/** One subscription of the detail of a person. */
export interface PersonSubscriptionItem {
  readonly id: string;
  readonly name: string;
  /** The provider family; null when the hub names none (an older one). */
  readonly provider: string | null;
  readonly to: string;
  readonly tokenShare: number;
  readonly estimatedPercent: number | null;
}

/** One person of the list. */
export interface PersonOverallItem {
  readonly person: PersonOverall;
  /** The place in the hub's order (0: who consumed most). */
  readonly order: number;
  readonly name: string;
  /** The period measures no quota (a chosen span): the bar is the share of the tokens. */
  readonly range: boolean;
  readonly subscriptions: readonly PersonSubscriptionItem[];
  /** The view per subscription with the period and the person as its filter. */
  readonly allTo: string;
}

/** The items of the list from the hub's people, in the hub's order; each subscription named as the pages name it, one
 *  they do not name (`UsageNames.known`) left out. */
export function personItems(
  people: readonly PersonOverall[],
  names: UsageNames,
  query: string,
  range: boolean,
): PersonOverallItem[] {
  return people.map((person, order) => ({
    person,
    order,
    name: names.person(person.userId),
    range,
    subscriptions: person.subscriptions
      .filter(names.known)
      .slice(0, PREVIEW)
      .map((use) => ({
        id: use.subscriptionId,
        name: names.title(use),
        provider: use.provider,
        to: `/subscriptions/usage/${encodeURIComponent(use.subscriptionId)}${query}`,
        tokenShare: use.tokenShare,
        estimatedPercent: use.estimatedPercent,
      })),
    allTo: `/subscriptions/usage/all${query}`,
  }));
}

export const personOverallKey = (item: PersonOverallItem): string => item.person.userId;
export const personOverallText = (item: PersonOverallItem): string => item.name;
export const personOverallAttributes = (item: PersonOverallItem) => ({
  'data-testid': 'subusage.people.row',
  'data-user': item.person.userId,
});

/** The filter of the view per subscription that keeps the ones a person used. */
export const PERSON_KEY = 'person';

/** The first subscriptions of one person (the detail) and the way to all of them. */
function PersonSubscriptions({ item }: { readonly item: PersonOverallItem }) {
  const { t, locale } = useTexts();
  return (
    <Overview
      total={item.person.subscriptionsTotal}
      limit={PREVIEW}
      allTo={item.allTo}
      filters={{ [PERSON_KEY]: item.person.userId }}
      testId="subusage.people.all"
    >
      <ul className="flex min-w-0 flex-col gap-1 pl-6 text-sm" data-testid="subusage.people.subs">
        {item.subscriptions.map((use) => (
          <li key={use.id} className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="subusage.people.sub">
            <Link
              className="inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]"
              to={use.to}
              data-testid="subusage.people.sub.link"
            >
              {use.name}
            </Link>
            <span className="text-xs text-gray-600" data-testid="subusage.people.sub.provider">
              {use.provider === null ? t('subusage.row.provider.unknown') : providerName(use.provider)}
            </span>
            <span className="tabular-nums text-gray-700" data-testid="subusage.people.sub.figures">
              {[
                use.estimatedPercent === null
                  ? t('subusage.people.sub.unmeasured')
                  : t('subusage.people.sub.quota', { percent: formatPercent(use.estimatedPercent / 100, locale) }),
                t('subusage.people.sub.tokens', { share: formatPercent(use.tokenShare, locale) }),
              ].join(' · ')}
            </span>
          </li>
        ))}
      </ul>
    </Overview>
  );
}

/** The consumption of a person as the row writes it: "≈ 60 % of one subscription", the tokens for a chosen span, a
 *  dash without a measured window. */
function consumed(
  t: ReturnType<typeof useTexts>['t'],
  locale: ReturnType<typeof useTexts>['locale'],
  item: PersonOverallItem,
): string {
  if (item.range) return t('subusage.tokens', { tokens: formatTokens(item.person.tokens, locale) });
  const percent = item.person.quotaPercent;
  return percent === null ? '–' : t('subusage.people.consumed', { percent: formatPercent(percent / 100, locale) });
}

/** The row of one person (module comment): one wrapping line, the detail on a line of its own below it. */
export function PersonOverallRow({ item }: RowProps<PersonOverallItem>) {
  const { t, locale } = useTexts();
  const { person, name } = item;
  const share = item.range ? person.tokenShare : person.quotaShare;
  const secondary = [
    ...(item.range ? [] : [t('subusage.tokens', { tokens: formatTokens(person.tokens, locale) })]),
    person.sessions === 1
      ? t('subusage.people.sessions.one')
      : t('subusage.people.sessions.many', { count: formatNumber(person.sessions, locale) }),
  ].join(' · ');
  return (
    // one line from `lg` (ten rows of the landing page within one and a half screens, calm pages C2): the name, the bar
    // and the figures in widths that hold their texts on one line, and the toggle of the detail, whose 44 px target
    // takes a line of 28 px (`-my-2`) and so never reaches into the next row; on a phone the name keeps one line
    // (the whole name as its title)
    <div
      className="flex min-w-0 flex-wrap items-center gap-x-4 [&>div>button]:-my-2"
      data-testid="subusage.people.person"
    >
      <span
        className="min-w-0 basis-full truncate font-medium md:shrink-0 md:basis-48 lg:basis-40"
        title={name}
        data-testid="subusage.people.name"
      >
        {name}
      </span>
      <span className="flex min-w-0 grow basis-40 items-center lg:basis-24">
        {share === null ? (
          <span className="text-sm text-gray-600" data-testid="subusage.people.unmeasured">
            {t('subusage.people.unmeasured')}
          </span>
        ) : (
          <UsageBar
            share={share}
            label={t(item.range ? 'subusage.people.bar.tokens' : 'subusage.people.bar', { name })}
            testId="subusage.people.share"
          />
        )}
      </span>
      {/* from `lg` the figures have fixed widths, so the bars of all rows start and end at the same place */}
      <span
        className="shrink-0 font-semibold tabular-nums lg:w-64 lg:whitespace-nowrap"
        data-testid="subusage.people.consumed"
      >
        {consumed(t, locale, item)}
      </span>
      <span
        className="shrink-0 text-sm tabular-nums text-gray-600 lg:w-52 lg:whitespace-nowrap"
        data-testid="subusage.people.secondary"
      >
        {secondary}
      </span>
      <Disclosure
        inline
        summary={t('subusage.people.subscriptions')}
        hint={formatNumber(person.subscriptionsTotal, locale)}
        testId="subusage.people.detail"
      >
        <PersonSubscriptions item={item} />
      </Disclosure>
    </div>
  );
}
