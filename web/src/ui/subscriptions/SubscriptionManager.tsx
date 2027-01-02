// The subscriptions of the user of both providers with "Add a subscription" (KOR-69, ADR-090; rules E-30, E-31), the
// page "Manage subscriptions" as a calm page (ADR-796): "Add a subscription" and "Add several subscriptions" first
// (KOR-73, ADR-100: `AddSeveral` when the device runs logins side by side; each finished login reads the list again
// while the batch stays open), then the figures the hub counts – how many subscriptions there are and how many of them
// wait for a login or a check of a person – and the first ones, one row each (`SubscriptionCard`). The page reads at
// most ten of them, in the hub's order: what waits for a person first, then the newest change. What only an opened
// record says (never logged in, not verifiable) the hub does not know, so the line below the list says that the full
// list is ordered by the status. "Show all {n}" leads to it, `/subscriptions/manage/all` (`SubscriptionManagerAll`:
// search, order, filters by provider, use and state), which reads every one. The list
// is the one of `loadOwnManaged`, read again after every change and, after a login, until the new subscription is listed
// (`useAdded`); the rows stay while it is read, so an open dialog and its outcome stay visible. A card with an open form keeps its place among the shown rows until the form is closed,
// whichever rows come before it now (`useShortList`), and in the full list also when it no longer passes the search or a
// filter or its place is outside the rows shown (`useFullList`). Each row is shown as soon as it is read; while the
// list is read, at first and again, and when it could not be read, the page states no number of it. ADR-1882 as amended
// on 2026-12-25: an active admin of an organization manages its subscriptions below the own ones (`OrgManager`), with the
// same rows; their full list is the same sub-page with the organization in its address (`?org=`). The page keeps the
// height of a calm page with both lists: beside that section they show at most `ROWS_TOGETHER` rows together, the own
// ones first.
import { useCallback, useMemo, useState } from 'react';
import { type OpenForms, PROGRAMS, type Subscription } from '../../core/credentials/subscriptions';
import { formatNumber } from '../../core/i18n';
import { attention, MANAGE_STATUSES, USE_KINDS, kindOfUse } from '../../core/subscriptions/manage-view';
import { nextInOrder } from '../../core/subscriptions/order';
import { loadOwnManaged, type OwnManaged, type Reading, unreadCode } from '../../core/subscriptions/ownmanage';
import { byTitle, providerName } from '../../core/subscriptions/subscriptions';
import type { FilterDef } from '../calm/FilterBar';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { ofWhole } from '../calm/orders';
import { type Figure, Overview, OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useAppEnv } from '../shell/context';
import { AddSeveral } from './AddSeveral';
import { AddSubscription } from './AddSubscription';
import { useAnyParallel, useProgram } from './fields';
import {
  AddedNote,
  compactRow,
  type Loaded,
  LoadState,
  type Managed,
  managedKey,
  ManagedRow,
  managedText,
  MoreLine,
  sameManaged,
  useAdded,
  useFullList,
  useLoaded,
  useOpenForms,
  useShortList,
} from './managed';
import { useAdminOrgs } from './orgNames';
import { OrgManager, useOrgManaged } from './OrgManager';
import { OrgName } from './UseEditor';
import { OWN, useListReload } from './writes';
import '../../core/i18n/lazy/subscription-login';

const OWNERS = [OWN];

/** The user's own subscriptions, or with `first` the first ones, each as soon as it is read, read again after a write
 *  (`useListReload`). `ended`: a read has ended before or a part of one held every row (`useLoaded`), so what is shown
 *  is no longer the first read's beginning. `open`: the cards with an open form, which the first ones hold as well. */
function useManaged(
  first: boolean,
  open?: OpenForms,
): {
  readonly state: Loaded<OwnManaged>;
  readonly reload: () => void;
  readonly ended: boolean;
} {
  const { app } = useAppEnv();
  const load = useCallback(
    (reading: Reading<OwnManaged>) => loadOwnManaged(app.tasks, { ...reading, readAt: nextInOrder() }, first, open),
    [app, first, open],
  );
  const loaded = useLoaded<OwnManaged>(load);
  useListReload(OWNERS, loaded.reload);
  return loaded;
}

/** The full list of an organization's subscriptions: the page of the own ones with the organization in its address. */
const allOfOrg = (org: string): string => `/subscriptions/manage/all?org=${org}`;

/** The most rows the own list and an organization's show together: with the section of the organization below the own
 *  list, more would take the page beyond the height of a calm page (ADR-796 C2). */
const ROWS_TOGETHER = 7;

export function SubscriptionManager() {
  const { t, locale } = useI18n();
  const forms = useOpenForms();
  const { state, reload, ended } = useManaged(true, forms.now);
  const [adding, setAdding] = useState<'none' | 'one' | 'several'>('none');
  // a device that runs logins of either program side by side takes several at once
  const several = useAnyParallel(useProgram().offered);
  const own = state.found;
  const items = own?.items;
  // a read that failed keeps what the hub said before it, which knows nothing of a login since
  const unlisted = own?.whole === true ? (own.numbers?.unlisted ?? null) : null;
  const { waiting, expect } = useAdded(state, items ?? null, unlisted, reload);
  const added = useCallback(
    (ids: readonly string[]) => {
      setAdding('none');
      expect(ids);
    },
    [expect],
  );
  const [round, setRound] = useState(0);
  // a move changes the own list and the organization's
  const moved = useCallback(() => {
    reload();
    setRound((value) => value + 1);
  }, [reload]);
  const room = useAdminOrgs().length > 0 ? ROWS_TOGETHER : OVERVIEW_LIMIT;
  const { count: listed, shown, limit } = useShortList(items, forms, room, reload, moved);
  const whole = state.kind === 'ready' && state.found.whole;
  // what the own list leaves; none until the first read has every row, so no row goes away again: what an older hub
  // still has to say of a login's need changes no number of rows. While the list is read again its rows stay, and so
  // does what they leave
  const left = ended ? Math.max(0, room - listed) : 0;
  const total = own?.numbers?.total ?? null;
  const asking = own?.numbers?.waiting ?? null;
  // no number of a list some of which is not read
  const count = (value: number | null) => (whole && value !== null ? formatNumber(value, locale) : '–');
  const figures: Figure[] = [
    { id: 'all', label: t('subscription-login.figure.all'), value: count(total) },
    {
      id: 'waiting',
      label: t('subscription-login.figure.waiting'),
      value: count(asking),
      ...(whole && asking !== null && asking > 0 && { tone: 'bad' as const }),
    },
  ];
  // the hub's number alone decides on the way to the full list, never what of the first rows opens here
  const more = total !== null && total > limit;
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="submanage.manager">
      {adding === 'one' && <AddSubscription onAdded={added} onClose={() => setAdding('none')} />}
      {adding === 'several' && <AddSeveral onAdded={expect} onClose={() => setAdding('none')} />}
      {adding === 'none' && (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={PRIMARY} onClick={() => setAdding('one')} data-testid="submanage.add">
            {t('subscription-login.add')}
          </button>
          {several && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => setAdding('several')}
              data-testid="submanage.add-several"
            >
              {t('subscription-login.batch')}
            </button>
          )}
        </div>
      )}
      <AddedNote waiting={waiting} testId="submanage" />
      <LoadState state={state} reload={reload} part={own} rows={listed} />
      {whole && listed === 0 && !more && waiting.length === 0 && (
        <p data-testid="submanage.empty">{t('subscription-login.empty')}</p>
      )}
      {(listed > 0 || more) && (
        <Overview
          figures={figures}
          total={whole ? total : null}
          more={more}
          limit={limit}
          allTo="/subscriptions/manage/all"
          testId="submanage.overview"
        >
          {listed > 0 && (
            <OverviewList
              items={shown}
              getKey={managedKey}
              Row={ManagedRow}
              label={t('subscription-login.list')}
              rowAttributes={compactRow}
              testId="submanage.list"
            />
          )}
          {more && <MoreLine testId="submanage.order" />}
        </Overview>
      )}
      <OrgManager allTo={allOfOrg} rows={left} round={round} onMoved={moved} />
    </section>
  );
}

/** The provider filter, the same for the own subscriptions and an organization's. */
const providerFilter = (label: string): FilterDef => ({
  key: 'program',
  label,
  options: PROGRAMS.map((value) => ({ value, label: providerName(value) })),
});

const matchesProvider = (entry: Managed, values: Readonly<Record<string, string>>): boolean =>
  values.program === '' || entry.item.provider === values.program;

const matchesManaged =
  (user: string | null) =>
  (entry: Managed, values: Readonly<Record<string, string>>): boolean =>
    matchesProvider(entry, values) &&
    (values.use === '' || kindOfUse(entry.item, user) === values.use) &&
    (values.state === '' || entry.item.status === values.state);

/** The full list of "Manage subscriptions" (`/subscriptions/manage/all`): every subscription as the row of the
 *  landing page, the ones that need attention first, with search (name, address, note, mailbox), order and the
 *  filters provider, use and state; with `?org=` those of that organization (`OrgAll`). */
export function SubscriptionManagerAll() {
  const [org] = useQueryParam('org');
  return org === '' ? <OwnAll /> : <OrgAll key={org} org={org} />;
}

function OwnAll() {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const user = useStore((state) => state.me.userId, app.store);
  const matches = useMemo(() => matchesManaged(user), [user]);
  const { state, reload } = useManaged(false);
  const own = state.found;
  const items = own?.items;
  // a list some of which is not read shows its rows, but neither their number nor "no subscription"
  const whole = state.kind === 'ready' && state.found.whole;
  // once it was whole its rows stay while it is read again, so they keep their places by name as well, also one whose
  // address changed; one that is new since then stands behind them until the list is whole again (state derived during
  // render)
  const [last, setLast] = useState<readonly Subscription[] | null>(null);
  if (whole && items !== undefined && items !== last) setLast(items);
  // a row that could not be read stands in the list with its number; the way to try again stands above it
  const unread = own !== null && unreadCode(own) !== null;
  const { onOpen, held } = useFullList();
  const rows = useMemo(
    () => (items ?? []).map((item): Managed => ({ item, onChanged: reload, onMoved: reload, onOpen })),
    [items, reload, onOpen],
  );
  const sorts = useMemo<readonly SortDef<Managed>[]>(() => {
    // titled by the address, as the rows are; over the whole list, which reads its parts by itself
    const placed = new Map((last ?? []).map((item) => [item.id, item]));
    const byName = (a: Managed, b: Managed): number => byTitle(a.item, b.item, locale);
    const known = (a: Managed, b: Managed): number => {
      const [first, second] = [placed.get(a.item.id), placed.get(b.item.id)];
      if (first === undefined || second === undefined)
        return Number(first === undefined) - Number(second === undefined);
      return byTitle(first, second, locale);
    };
    return [
      { id: 'attention', label: t('subscription-login.sort.attention'), compare: (a, b) => attention(a.item, b.item) },
      { id: 'name', label: t('subscription-login.sort.name'), compare: last === null ? ofWhole(byName) : known },
      // the order the list is read in: the most room of the week first
      { id: 'room', label: t('subscription-login.sort.room'), compare: () => 0 },
    ];
  }, [t, locale, last]);
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      providerFilter(t('subscription-login.provider')),
      {
        key: 'use',
        label: t('subscription-login.use.open'),
        options: USE_KINDS.map((value) => ({ value, label: t(`subscription-login.use.kind.${value}`) })),
      },
      {
        key: 'state',
        label: t('subscription-login.filter.state'),
        options: MANAGE_STATUSES.map((value) => ({ value, label: t(`subscription-login.state.${value}`) })),
      },
    ],
    [t],
  );
  return (
    <FullListPage<Managed>
      title={t('subscription-login.all.title')}
      back={{ to: '/subscriptions/manage', label: t('shell.page.manage') }}
      listId="subscriptions.manage"
      items={rows}
      getKey={managedKey}
      Row={ManagedRow}
      same={sameManaged}
      text={managedText}
      searchLabel={t('subscription-login.all.search')}
      localSearch
      sorts={sorts}
      filters={filters}
      held={held}
      matches={matches}
      {...((!whole || unread) &&
        rows.length > 0 && {
          intro: <LoadState state={state} reload={reload} part={own} rows={rows.length} />,
        })}
      hasMore={!whole}
      ready={whole || rows.length > 0}
      empty={
        !whole ? (
          <LoadState state={state} reload={reload} part={own} />
        ) : (
          <p data-testid="submanage.empty">{t('subscription-login.empty')}</p>
        )
      }
      testId="submanage.all"
    />
  );
}

const matchesOrg = (entry: Managed, values: Readonly<Record<string, string>>): boolean =>
  matchesProvider(entry, values) && (values.state === '' || entry.item.status === values.state);

/** The full list of an organization's subscriptions of both providers, for its active admin. */
function OrgAll({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const admin = useAdminOrgs().includes(org);
  return admin ? (
    <OrgAllList org={org} />
  ) : (
    <FullListPage<Managed>
      title={t('subscription-login.org.all.title')}
      back={{ to: '/subscriptions/manage', label: t('shell.page.manage') }}
      listId="subscriptions.manage.org"
      items={[]}
      getKey={managedKey}
      Row={ManagedRow}
      ready={false}
      empty={<p data-testid="orgmanage.not-admin">{t('subscription-login.org.not-admin')}</p>}
      testId="orgmanage.all"
    />
  );
}

function OrgAllList({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const { state, reload } = useOrgManaged(org, false);
  const { found } = state;
  // no number of a list that is being read or could not be read, as for the own one
  const whole = state.kind === 'ready';
  const { onOpen, held } = useFullList();
  const rows = useMemo(
    () => (found?.items ?? []).map((item): Managed => ({ item, onChanged: reload, onMoved: reload, onOpen })),
    [found, reload, onOpen],
  );
  const sorts = useMemo<readonly SortDef<Managed>[]>(
    () => [
      { id: 'attention', label: t('subscription-login.sort.attention'), compare: (a, b) => attention(a.item, b.item) },
      {
        id: 'name',
        label: t('subscription-login.sort.name'),
        // titled by the address, as the rows are; the list comes in one answer, so its rows are always the whole one
        compare: (a, b) => byTitle(a.item, b.item, locale),
      },
    ],
    [t, locale],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      providerFilter(t('subscription-login.provider')),
      {
        key: 'state',
        label: t('subscription-login.filter.state'),
        options: MANAGE_STATUSES.map((value) => ({ value, label: t(`subscription-login.state.${value}`) })),
      },
    ],
    [t],
  );
  return (
    <FullListPage<Managed>
      title={t('subscription-login.org.all.title')}
      back={{ to: '/subscriptions/manage', label: t('shell.page.manage') }}
      listId="subscriptions.manage.org"
      items={rows}
      getKey={managedKey}
      Row={ManagedRow}
      same={sameManaged}
      text={managedText}
      searchLabel={t('subscription-login.all.search')}
      localSearch
      sorts={sorts}
      filters={filters}
      held={held}
      matches={matchesOrg}
      intro={
        <>
          <OrgName org={org} />
          {rows.length > 0 && <LoadState state={state} reload={reload} testId="orgmanage" rows={rows.length} />}
        </>
      }
      hasMore={!whole}
      ready={whole || rows.length > 0}
      empty={
        !whole ? (
          <LoadState state={state} reload={reload} testId="orgmanage" />
        ) : (
          <p data-testid="orgmanage.empty">{t('subscription-login.org.empty')}</p>
        )
      }
      testId="orgmanage.all"
    />
  );
}
