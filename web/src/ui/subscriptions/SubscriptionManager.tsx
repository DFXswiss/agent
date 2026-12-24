// The Claude subscriptions of the user with "Add a subscription" (KOR-69, ADR-090; rules E-30, E-31), the page
// "Manage subscriptions" as a calm page (ADR-796): "Add a subscription" and "Add several subscriptions" first
// (KOR-73, ADR-100: `AddSeveral` when the device runs logins side by side; each finished login reads the list again
// while the batch stays open), then the figures – how many subscriptions the list holds and how many of them carry
// each status (rule E-58: numbers of rows, no rule of the page's own) – and the ten subscriptions that need
// attention first (a login, then the ones not verified), one row each (`SubscriptionCard`). "Show all {n}" leads to
// the full list `/subscriptions/manage/all` (`SubscriptionManagerAll`: search, order, filters by use and state). The
// list is the one of `loadSubscriptions`, read again after every change; the rows stay while it is read, so an open
// dialog and its outcome stay visible.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { loadSubscriptions, type Subscription } from '../../core/credentials/subscriptions';
import { formatNumber } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import { attention, MANAGE_STATUSES, manageCounts, USE_KINDS, kindOfUse } from '../../core/subscriptions/manage-view';
import type { FilterDef } from '../calm/FilterBar';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { type Figure, Overview, OverviewList } from '../calm/Overview';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { BUTTON, PRIMARY } from '../settings/sections/credentials/DevicePicker';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { AddSeveral } from './AddSeveral';
import { AddSubscription } from './AddSubscription';
import { useParallel } from './fields';
import { STATUS_TONE, SubscriptionCard } from './SubscriptionCard';
import '../../core/i18n/lazy/subscription-login';

type State =
  | { readonly kind: 'loading'; readonly items: readonly Subscription[] | null }
  | { readonly kind: 'ready'; readonly items: readonly Subscription[] }
  | { readonly kind: 'error'; readonly code: string };

/** The user's subscriptions, read when shown and again on `reload`; the list stays while it is read again. */
function useManaged(): { readonly state: State; readonly reload: () => void } {
  const { app } = useAppEnv();
  const [state, setState] = useState<State>({ kind: 'loading', items: null });
  const reload = useCallback(
    () => setState((current) => ({ kind: 'loading', items: current.kind === 'ready' ? current.items : null })),
    [],
  );
  useEffect(() => {
    if (state.kind !== 'loading') return;
    // a list that arrives after the manager is gone (or after a newer reload) sets nothing
    let current = true;
    loadSubscriptions(app.tasks).then(
      (items) => current && setState({ kind: 'ready', items }),
      (error: unknown) => current && setState({ kind: 'error', code: requestErrorCode(error) }),
    );
    return () => {
      current = false;
    };
  }, [app, state]);
  return { state, reload };
}

/** One subscription of a list with what its row needs to read the list again. */
interface Managed {
  readonly item: Subscription;
  readonly onChanged: () => void;
}

const managedKey = (entry: Managed): string => entry.item.id;
const sameManaged = (a: Managed, b: Managed): boolean => a.item === b.item && a.onChanged === b.onChanged;

function ManagedRow({ item }: RowProps<Managed>) {
  return <SubscriptionCard item={item.item} onChanged={item.onChanged} />;
}

/** While the list is not there: "Loading", or the failure with "Try again". */
function LoadState({ state, reload }: { readonly state: State; readonly reload: () => void }) {
  const { t } = useI18n();
  const reason = useReason();
  if (state.kind === 'error')
    return (
      <>
        <p role="alert" data-testid="submanage.failed" data-code={state.code}>
          {t('subscription-login.load-failed', { reason: reason(state.code) })}
        </p>
        <button type="button" className={`${BUTTON} self-start`} onClick={reload} data-testid="submanage.retry">
          {t('subscription-login.retry')}
        </button>
      </>
    );
  if (state.kind === 'loading' && state.items === null)
    return (
      <p aria-live="polite" data-testid="submanage.loading">
        {t('subscription-login.loading')}
      </p>
    );
  return null;
}

const itemsOf = (state: State): readonly Subscription[] | null => (state.kind === 'error' ? null : state.items);

export function SubscriptionManager() {
  const { t, locale } = useI18n();
  const { state, reload } = useManaged();
  const [adding, setAdding] = useState<'none' | 'one' | 'several'>('none');
  const parallel = useParallel();
  const added = useCallback(() => {
    setAdding('none');
    reload();
  }, [reload]);
  const items = itemsOf(state);
  // the ones that need attention first
  const rows = useMemo(
    () => [...(items ?? [])].sort(attention).map((item): Managed => ({ item, onChanged: reload })),
    [items, reload],
  );
  const counts = manageCounts(items ?? []);
  const count = (value: number) => formatNumber(value, locale);
  const figures: Figure[] = [
    { id: 'all', label: t('subscription-login.figure.all'), value: count(counts.all) },
    // rule E-58: one figure per status, each the number of rows that carry exactly that status, in the words of the
    // rows; the colour of a status only while a row has it
    ...MANAGE_STATUSES.map((status): Figure => ({
      id: status,
      label: t(`subscription-login.state.${status}`),
      value: count(counts.status[status]),
      ...(counts.status[status] > 0 && { tone: STATUS_TONE[status] }),
    })),
  ];
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="submanage.manager">
      {adding === 'one' && <AddSubscription onAdded={added} onClose={() => setAdding('none')} />}
      {adding === 'several' && <AddSeveral onAdded={reload} onClose={() => setAdding('none')} />}
      {adding === 'none' && (
        <div className="flex flex-wrap gap-2">
          <button type="button" className={PRIMARY} onClick={() => setAdding('one')} data-testid="submanage.add">
            {t('subscription-login.add')}
          </button>
          {(parallel === true || parallel === null) && (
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
      <LoadState state={state} reload={reload} />
      {state.kind === 'ready' && state.items.length === 0 && (
        <p data-testid="submanage.empty">{t('subscription-login.empty')}</p>
      )}
      {rows.length > 0 && (
        <Overview figures={figures} total={rows.length} allTo="/subscriptions/manage/all" testId="submanage.overview">
          <OverviewList
            items={rows}
            getKey={managedKey}
            Row={ManagedRow}
            label={t('subscription-login.list')}
            rowAttributes={compactRow}
            testId="submanage.list"
          />
        </Overview>
      )}
    </section>
  );
}

/** A row of the landing page: from `md` its controls (full touch targets) give it its height, so it needs little
 *  space of its own above and below them and ten rows fit the height of a calm page. */
const COMPACT = { className: 'md:py-1' } as const;
const compactRow = () => COMPACT;

const managedText = (entry: Managed): string =>
  [entry.item.name, entry.item.email, entry.item.note, entry.item.mailbox].filter((part) => part !== null).join(' ');

const matchesManaged = (entry: Managed, values: Readonly<Record<string, string>>): boolean =>
  (values.use === '' || kindOfUse(entry.item) === values.use) &&
  (values.state === '' || entry.item.status === values.state);

/** The full list of "Manage subscriptions" (`/subscriptions/manage/all`): every subscription as the row of the
 *  landing page, the ones that need attention first, with search (name, address, note, mailbox), order and the
 *  filters use and state. */
export function SubscriptionManagerAll() {
  const { t, locale } = useI18n();
  const { state, reload } = useManaged();
  const items = itemsOf(state);
  const rows = useMemo(() => (items ?? []).map((item): Managed => ({ item, onChanged: reload })), [items, reload]);
  const sorts = useMemo<readonly SortDef<Managed>[]>(
    () => [
      { id: 'attention', label: t('subscription-login.sort.attention'), compare: (a, b) => attention(a.item, b.item) },
      {
        id: 'name',
        label: t('subscription-login.sort.name'),
        compare: (a, b) => (a.item.name ?? '').localeCompare(b.item.name ?? '', locale),
      },
      // the order the list is read in: the most room of the week first
      { id: 'room', label: t('subscription-login.sort.room'), compare: () => 0 },
    ],
    [t, locale],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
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
      matches={matchesManaged}
      ready={items !== null}
      empty={
        items === null ? (
          <LoadState state={state} reload={reload} />
        ) : (
          <p data-testid="submanage.empty">{t('subscription-login.empty')}</p>
        )
      }
      testId="submanage.all"
    />
  );
}
