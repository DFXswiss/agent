// The subscriptions of the reader's organizations that need an admin (`/subscriptions/orgs`, ADR-1892, ADR-796 section
// 13; a route of the switch `org_subscriptions`): a full list of its own (`FullListPage`), linked from the overview
// `/subscriptions` and, while one of them waits, from "Needs a decision" of the home page.
//
// - ONE list over every organization the reader is an active admin of: the subscriptions the hub names as waiting for a
//   login or a check, the longest waiting first, then each record whose address could not be stored for the members
//   (`useOrgSubscriptions`, `OrgEntryRow` with "Log in now" and "Own mailbox").
// - Above it what concerns an organization's records as a whole (`OrgNotices`): a rotation that is due, signatures the
//   hub has not checked yet, addresses that were not stored, a read that failed.
// - The search over the titles, names and organizations (in the state of the page only, never in the address: the titles
//   are e-mail addresses), "Sort by" (`?sort=`) and, with more than one organization or a chosen one, the filter of it
//   (`?org=`). One the reader is no admin of any more stays chosen as "Not available", without rows, until "Reset".
//
// The list `/subscriptions/manage/all?org=<id>` is another one: every subscription of ONE organization to manage it. It
// has neither the hub's set of the waiting ones nor these notices.
import { useMemo } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import '../../../core/i18n/lazy/subscription-login';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useQueryParam } from '../../calm/useQuery';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { useAdminOrgs, useOrgNames } from '../../subscriptions/orgNames';
import {
  hasNotices,
  type OrgEntry,
  OrgEntryRow,
  OrgNotices,
  useOrgSubscriptions,
} from '../../subscriptions/OrgSubscriptions';
import { TICK_MS, useTexts } from '../../subscriptions/texts';

const ORG_KEY = 'org';

/** One row of the list: the subscription, its title and what the search matches. */
interface Item {
  readonly entry: OrgEntry;
  readonly title: string;
  readonly text: string;
  readonly now: number;
}

const itemKey = ({ entry }: Item): string => `${entry.row.org}:${entry.row.key}`;
const itemText = (item: Item): string => item.text;
const sameItem = (a: Item, b: Item): boolean =>
  a.entry === b.entry && a.title === b.title && a.text === b.text && a.now === b.now;
const matches = ({ entry }: Item, values: Readonly<Record<string, string>>): boolean =>
  (values[ORG_KEY] ?? '') === '' || entry.row.org === values[ORG_KEY];
/** Since when it waits (one the hub names no time for first, as `orgWaiting`); a row that waits for nothing last. */
const since = ({ entry }: Item): number => (entry.waits ? (entry.row.need?.since ?? 0) : Number.MAX_SAFE_INTEGER);

function Row({ item }: { readonly item: Item }) {
  return <OrgEntryRow entry={item.entry} now={item.now} />;
}

function OrgList() {
  const { t, locale, recordTitle } = useTexts();
  const now = useNow(true, TICK_MS);
  const list = useOrgSubscriptions();
  const orgs = useAdminOrgs();
  const names = useOrgNames(orgs);
  const items = useMemo(() => {
    const named = new Map(names);
    return list.entries.map((entry): Item => {
      const { row } = entry;
      const title = recordTitle(row.key, row.email, row.code);
      return { entry, title, text: [title, row.name ?? '', named.get(row.org) ?? ''].join(' '), now };
    });
  }, [list.entries, names, now, recordTitle]);
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      {
        id: 'waiting',
        label: t('subscription-login.org.sort.waiting'),
        compare: (a, b) => since(a) - since(b),
      },
      { id: 'name', label: t('subscriptions.sort.name'), compare: (a, b) => a.title.localeCompare(b.title, locale) },
    ],
    [t, locale],
  );
  const [chosen] = useQueryParam(ORG_KEY);
  const filters = useMemo<readonly FilterDef[]>(() => {
    // a chosen organization whose admin the reader is no longer stays the choice, named in words (never its ID): no row
    // matches it, and its chip and "Reset" lead back to the others
    const gone = chosen !== '' && !names.some(([value]) => value === chosen);
    if (names.length < 2 && chosen === '') return [];
    return [
      {
        key: ORG_KEY,
        label: t('subscription-login.org.filter'),
        options: [
          ...names.map(([value, name]) => ({ value, label: name === '' ? t('orgs.unnamed') : name })),
          ...(gone ? [{ value: chosen, label: t('subscription-login.org.filter.gone') }] : []),
        ],
      },
    ];
  }, [t, names, chosen]);
  // "nothing waits" only once every organization was read and none has a signature the hub still has to check
  const nothing = list.orgs.every(({ state }) => state?.kind === 'ready' && state.found.unchecked === 0);
  return (
    <FullListPage<Item>
      title={t('subscription-login.org.waiting.title')}
      back={{ to: '/subscriptions', label: t('subscriptions.title') }}
      listId="subscriptions.org-waiting"
      items={items}
      getKey={itemKey}
      Row={Row}
      same={sameItem}
      text={itemText}
      searchLabel={t('subscription-login.org.waiting.search')}
      localSearch
      sorts={sorts}
      filters={filters}
      matches={matches}
      {...(hasNotices(list) && { intro: <OrgNotices list={list} /> })}
      ready={!list.pending && (items.length > 0 || nothing)}
      empty={
        list.pending ? (
          <p data-testid="orgsubs.loading">{t('subscriptions.loading')}</p>
        ) : (
          nothing && (
            <p className="px-4 py-2 text-sm text-gray-600" data-testid="orgsubs.empty">
              {t('subscriptions.waiting.none')}
            </p>
          )
        )
      }
      testId="orgsubs"
    />
  );
}

export function OrgSubscriptionsScreen() {
  const { t } = useTexts();
  const { app } = useAppEnv();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const admin = useAdminOrgs().length > 0;
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search, location.hash)} replace />;
  if (admin) return <OrgList />;
  return (
    <FullListPage<Item>
      title={t('subscription-login.org.waiting.title')}
      back={{ to: '/subscriptions', label: t('subscriptions.title') }}
      listId="subscriptions.org-waiting"
      items={[]}
      getKey={itemKey}
      Row={Row}
      ready={false}
      empty={<p data-testid="orgsubs.not-admin">{t('subscription-login.org.not-admin')}</p>}
      testId="orgsubs"
    />
  );
}
