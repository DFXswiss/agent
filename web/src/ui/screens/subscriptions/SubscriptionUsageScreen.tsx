// The pages of "Who used how much" of the category "AI subscriptions" (ADR-103, 2026-12-02; calm pages ADR-796):
//
// - `/subscriptions/usage` (`SubscriptionUsageScreen`), the landing page: the overview `UsageOverview` – the figures
//   of the people, the ten people who consumed most (the owner's decision of 2026-12-11: per person; the subscription
//   is a detail), the view per subscription and the unused ones as secondary links; a link leads back to "My
//   subscriptions";
// - `/subscriptions/usage/people` (`SubscriptionUsagePeopleScreen`), its full list of the people with search and
//   order (the most consumed first, the most tokens, the name);
// - `/subscriptions/usage/all` (`SubscriptionUsageAllScreen`), the view per subscription: every subscription of the
//   answer with search, order and filters (used or unused, own or another owner's, used by one person);
// - `/subscriptions/usage/:subscription` (`SubscriptionUsageDetailScreen`), one subscription: its span, its measured
//   use, its total and the people who used it, each with the tokens by kind and the ten latest sessions on request;
// - `/subscriptions/usage/:subscription/people/:person` (`SubscriptionUsageSessionsScreen`), every session of one of
//   them on it, the latest use first, as many as the hub lists.
//
// The same rule on all of them: only the unlocked user, and the usage only once the user's subscriptions are read (it
// names each subscription by them); heading and explanation stand at once. The usage is read only while one of these
// pages is open, for the period of its address (`useUsagePeriod`), which the links between them keep. The pages are
// loaded lazily like the other screens.
import { useMemo } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { PREVIEW } from '../../../core/org/pages';
import type { SubscriptionRow } from '../../../core/subscriptions/subscriptions';
import { byFullest, byShare, byTokens, isUsed } from '../../../core/subscriptions/usage-view';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { InfoRow } from '../../calm/Info';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { TICK_MS, useTexts } from '../../subscriptions/texts';
import { UsageHeader, UsageOverview } from '../../subscriptions/UsageOverview';
import {
  PeriodSwitch,
  UsageInfo,
  type UsageItem,
  usageAttributes,
  usageItems,
  usageKey,
  UsageRow,
  UsageStatus,
  usageText,
} from '../../subscriptions/UsageParts';
import {
  personAttributes,
  type PersonItem,
  personKey,
  PersonRow,
  personText,
  sameSession,
  sessionAttributes,
  type SessionItem,
  sessionKey,
  SessionRow,
  sessionText,
  UsageFacts,
  useSessionItems,
} from '../../subscriptions/UsagePeople';
import {
  PERSON_KEY,
  personItems,
  personOverallAttributes,
  type PersonOverallItem,
  personOverallKey,
  PersonOverallRow,
  personOverallText,
} from '../../subscriptions/UsagePersons';
import { type SubscriptionsState, useSubscriptions } from '../../subscriptions/useSubscriptions';
import { useUsage, useUsageNames, useUsagePeriod } from '../../subscriptions/useUsage';
import { PAGE } from '../../calm/Page';

const MAIN = PAGE;
const BACK = 'inline-flex min-h-11 items-center gap-1 self-start text-sm text-blue-800 underline';

/** The unlocked user's subscriptions and the clock of the page, or where a locked user is sent. */
function useUsagePage(): { readonly locked: string | null; readonly subs: SubscriptionsState; readonly now: number } {
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const subs = useSubscriptions();
  const now = useNow(true, TICK_MS);
  return { locked: unlocked ? null : loginTarget(location.pathname, location.search, location.hash), subs, now };
}

export function SubscriptionUsageScreen() {
  const { t } = useTexts();
  const { locked, subs } = useUsagePage();
  if (locked !== null) return <Navigate to={locked} replace />;
  return (
    <main className={MAIN} data-testid="subscriptions.usage.page">
      <Link className={BACK} to="/subscriptions" data-testid="subscriptions.usage.back">
        <span aria-hidden="true">←</span>
        {t('subscriptions.usage.back')}
      </Link>
      <UsageHeader />
      <SubscriptionsLoadState rows={subs.rows} error={subs.error} reload={subs.reload} />
      {subs.rows !== null && <UsageOverview rows={subs.rows} />}
    </main>
  );
}

/** A sub-page while the user's subscriptions are read (or could not be): the way back, its heading with the (i) of the
 *  page (`people`: the one of the list of the people) and that state. */
function Waiting({
  title,
  subs,
  people = false,
}: {
  readonly title: string;
  readonly subs: SubscriptionsState;
  readonly people?: boolean;
}) {
  const { t } = useTexts();
  const { period } = useUsagePeriod();
  return (
    <main className={MAIN} data-testid="subscriptions.usage.waiting">
      <Link className={BACK} to="/subscriptions/usage" data-testid="subscriptions.usage.up">
        <span aria-hidden="true">←</span>
        {t('subusage.title')}
      </Link>
      <InfoRow info={<UsageInfo topic={title} range={period === 'range'} people={people} />}>
        <h1 className="text-[26px] leading-8 font-bold tracking-tight">{title}</h1>
      </InfoRow>
      <SubscriptionsLoadState rows={subs.rows} error={subs.error} reload={subs.reload} />
    </main>
  );
}

/** The order of the people: the hub's (the most consumed first). */
const byOrder = (a: PersonOverallItem, b: PersonOverallItem): number => a.order - b.order;

function UsagePeople({ rows }: { readonly rows: readonly SubscriptionRow[] }) {
  const { t, locale } = useTexts();
  const state = useUsagePeriod();
  const usage = useUsage(state.period, state.range);
  const names = useUsageNames(rows, usage.answer?.subscriptions);
  const answer = usage.invalid ? null : usage.answer;
  const range = state.period === 'range';
  const items = useMemo(
    () => (answer === null ? [] : personItems(answer.people, names, state.query, range)),
    [answer, names, state.query, range],
  );
  const sorts = useMemo<readonly SortDef<PersonOverallItem>[]>(
    () => [
      { id: 'consumed', label: t('subusage.sort.consumed'), compare: byOrder },
      {
        id: 'tokens',
        label: t('subusage.sort.tokens'),
        compare: (a, b) => b.person.tokens - a.person.tokens || byOrder(a, b),
      },
      {
        id: 'name',
        label: t('subusage.sort.name'),
        compare: (a, b) => a.name.localeCompare(b.name, locale) || byOrder(a, b),
      },
    ],
    [t, locale],
  );
  return (
    <FullListPage<PersonOverallItem>
      title={t('subusage.people.title')}
      info={<UsageInfo topic={t('subusage.people.title')} range={range} people />}
      back={{ to: `/subscriptions/usage${state.query}`, label: t('subusage.title') }}
      listId="subscriptions.usage.persons"
      items={items}
      getKey={personOverallKey}
      Row={PersonOverallRow}
      rowAttributes={personOverallAttributes}
      text={personOverallText}
      searchLabel={t('subusage.detail.search')}
      localSearch
      sorts={sorts}
      ready={answer !== null}
      intro={<PeriodSwitch state={state} invalid={usage.invalid} />}
      empty={
        answer === null ? (
          <UsageStatus usage={usage} />
        ) : (
          <p className="text-gray-700" data-testid="subusage.empty">
            {t('subusage.empty')}
          </p>
        )
      }
      testId="subusage.people"
    />
  );
}

export function SubscriptionUsagePeopleScreen() {
  const { t } = useTexts();
  const { locked, subs } = useUsagePage();
  if (locked !== null) return <Navigate to={locked} replace />;
  if (subs.rows === null) return <Waiting title={t('subusage.people.title')} subs={subs} people />;
  return <UsagePeople rows={subs.rows} />;
}

const matchesUsage = (item: UsageItem, values: Readonly<Record<string, string>>): boolean =>
  (values.use === '' || (values.use === 'used') === isUsed(item.usage)) &&
  (values.owner === '' || (values.owner === 'own') === item.usage.own) &&
  (values[PERSON_KEY] === '' || item.usage.people.some((person) => person.userId === values[PERSON_KEY]));

function UsageAll({ rows, now }: { readonly rows: readonly SubscriptionRow[]; readonly now: number }) {
  const { t, locale } = useTexts();
  const state = useUsagePeriod();
  const usage = useUsage(state.period, state.range);
  const names = useUsageNames(rows, usage.answer?.subscriptions);
  const answer = usage.invalid ? null : usage.answer;
  const list = answer === null ? null : names.listed;
  const people = answer?.people ?? null;
  const items = useMemo(
    () => (list === null ? [] : usageItems(list, names, state.query, now)),
    [list, names, state.query, now],
  );
  const sorts = useMemo<readonly SortDef<UsageItem>[]>(
    () => [
      { id: 'fullest', label: t('subusage.sort.fullest'), compare: (a, b) => byFullest(a.usage, b.usage) },
      { id: 'tokens', label: t('subusage.sort.tokens'), compare: (a, b) => byTokens(a.usage, b.usage) },
      {
        id: 'name',
        label: t('subusage.sort.name'),
        compare: (a, b) => a.name.localeCompare(b.name, locale) || byFullest(a.usage, b.usage),
      },
    ],
    [t, locale],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: 'use',
        label: t('subusage.filter.use'),
        options: ['used', 'unused'].map((value) => ({ value, label: t(`subusage.filter.use.${value}`) })),
      },
      {
        key: 'owner',
        label: t('subusage.filter.owner'),
        options: ['own', 'foreign'].map((value) => ({ value, label: t(`subusage.filter.owner.${value}`) })),
      },
      {
        key: PERSON_KEY,
        label: t('subusage.filter.person'),
        options: (people ?? []).map(({ userId }) => ({ value: userId, label: names.person(userId) })),
      },
    ],
    [t, people, names],
  );
  return (
    <FullListPage<UsageItem>
      title={t('subusage.all.title')}
      info={<UsageInfo topic={t('subusage.all.title')} range={state.period === 'range'} />}
      back={{ to: `/subscriptions/usage${state.query}`, label: t('subusage.title') }}
      listId="subscriptions.usage"
      items={items}
      getKey={usageKey}
      Row={UsageRow}
      rowAttributes={usageAttributes}
      text={usageText}
      searchLabel={t('subusage.all.search')}
      localSearch
      sorts={sorts}
      filters={filters}
      matches={matchesUsage}
      ready={list !== null}
      intro={<PeriodSwitch state={state} invalid={usage.invalid} />}
      empty={
        list === null ? (
          <UsageStatus usage={usage} />
        ) : (
          <p className="text-gray-700" data-testid="subusage.empty">
            {t('subusage.empty')}
          </p>
        )
      }
      testId="subusage.all"
    />
  );
}

export function SubscriptionUsageAllScreen() {
  const { t } = useTexts();
  const { locked, subs, now } = useUsagePage();
  if (locked !== null) return <Navigate to={locked} replace />;
  if (subs.rows === null) return <Waiting title={t('subusage.all.title')} subs={subs} />;
  return <UsageAll rows={subs.rows} now={now} />;
}

function UsageDetail({
  rows,
  now,
  id,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly now: number;
  readonly id: string;
}) {
  const { t, locale } = useTexts();
  const state = useUsagePeriod();
  const usage = useUsage(state.period, state.range, id, PREVIEW);
  const names = useUsageNames(rows, usage.answer?.subscriptions);
  const list = usage.invalid || usage.answer === null ? null : names.listed;
  const found = list?.find((item) => item.subscriptionId === id) ?? null;
  const items = useMemo(
    () =>
      found === null
        ? []
        : found.people.map((person): PersonItem => ({
            person,
            name: names.person(person.userId),
            sessionsTo: `/subscriptions/usage/${id}/people/${person.userId}${state.query}`,
          })),
    [found, names, id, state.query],
  );
  const sorts = useMemo<readonly SortDef<PersonItem>[]>(
    () => [
      { id: 'share', label: t('subusage.sort.share'), compare: (a, b) => byShare(a.person, b.person) },
      {
        id: 'name',
        label: t('subusage.sort.name'),
        compare: (a, b) => a.name.localeCompare(b.name, locale) || byShare(a.person, b.person),
      },
    ],
    [t, locale],
  );
  const title = found === null ? t('subusage.detail.title') : names.title(found);
  return (
    <FullListPage<PersonItem>
      title={title}
      info={<UsageInfo topic={title} range={state.period === 'range'} />}
      back={{ to: `/subscriptions/usage${state.query}`, label: t('subusage.title') }}
      listId="subscriptions.usage.people"
      items={items}
      getKey={personKey}
      Row={PersonRow}
      rowAttributes={personAttributes}
      text={personText}
      searchLabel={t('subusage.detail.search')}
      localSearch
      sorts={sorts}
      ready={list !== null}
      intro={
        <>
          <PeriodSwitch state={state} invalid={usage.invalid} />
          {found !== null && (
            <UsageFacts usage={found} name={names.title(found)} shared={names.shared(found)} now={now} />
          )}
        </>
      }
      empty={
        list === null ? (
          <UsageStatus usage={usage} />
        ) : found === null ? (
          <p className="text-gray-700" data-testid="subusage.detail.gone">
            {t('subusage.detail.gone')}
          </p>
        ) : null
      }
      testId="subusage.detail"
    />
  );
}

export function SubscriptionUsageDetailScreen() {
  const { t } = useTexts();
  // the route names the subscription
  const { subscription } = useParams() as { subscription: string };
  const { locked, subs, now } = useUsagePage();
  if (locked !== null) return <Navigate to={locked} replace />;
  if (subs.rows === null) return <Waiting title={t('subusage.detail.title')} subs={subs} />;
  return <UsageDetail rows={subs.rows} now={now} id={subscription} />;
}

/** The sessions of one person on one subscription (module comment). */
function UsageSessions({
  rows,
  id,
  user,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly id: string;
  readonly user: string;
}) {
  const { t } = useTexts();
  const state = useUsagePeriod();
  const usage = useUsage(state.period, state.range, id);
  const names = useUsageNames(rows, usage.answer?.subscriptions);
  const list = usage.invalid || usage.answer === null ? null : names.listed;
  const found = list?.find((item) => item.subscriptionId === id) ?? null;
  const person = found?.people.find((item) => item.userId === user) ?? null;
  const items = useSessionItems(person);
  const sorts = useMemo<readonly SortDef<SessionItem>[]>(
    () => [
      { id: 'last', label: t('subusage.sort.last'), compare: (a, b) => b.use.lastAt - a.use.lastAt },
      { id: 'tokens', label: t('subusage.sort.tokens'), compare: (a, b) => b.use.tokens - a.use.tokens },
    ],
    [t],
  );
  return (
    <FullListPage<SessionItem>
      title={t('subusage.sessions.title', { name: names.person(user) })}
      back={{
        to: `/subscriptions/usage/${id}${state.query}`,
        label: found === null ? t('subusage.detail.title') : names.title(found),
      }}
      listId="subscriptions.usage.sessions"
      items={items}
      getKey={sessionKey}
      Row={SessionRow}
      same={sameSession}
      rowAttributes={sessionAttributes}
      text={sessionText}
      searchLabel={t('subusage.sessions.search')}
      localSearch
      sorts={sorts}
      ready={list !== null}
      intro={
        <>
          <PeriodSwitch state={state} invalid={usage.invalid} />
          {/* the hub cuts after 500 sessions: the figures of the person cover all of them */}
          {person !== null && person.bySessionTruncated && (
            <p className="text-sm text-gray-700" data-testid="subusage.session.cut">
              {t('subusage.session.cut')}
            </p>
          )}
        </>
      }
      empty={
        list === null ? (
          <UsageStatus usage={usage} />
        ) : (
          <p className="text-gray-700" data-testid="subusage.sessions.none">
            {t('subusage.sessions.none')}
          </p>
        )
      }
      testId="subusage.sessions.all"
    />
  );
}

export function SubscriptionUsageSessionsScreen() {
  const { t } = useTexts();
  // the route names both
  const { subscription, person } = useParams() as { subscription: string; person: string };
  const { locked, subs } = useUsagePage();
  if (locked !== null) return <Navigate to={locked} replace />;
  if (subs.rows === null) return <Waiting title={t('subusage.sessions')} subs={subs} />;
  return <UsageSessions rows={subs.rows} id={subscription} user={person} />;
}
