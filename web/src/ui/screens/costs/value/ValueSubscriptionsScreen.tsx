// The counted subscriptions of the AI value overview with their tiers (ADR-1164 sections 3 and 4, 06-web.md section
// 9.3a, route `/o/:org/costs/value/subscriptions`), a full list (C4): every subscription the organization counts in the
// period, as the hub answers it to an organization admin (`?part=subscriptions`, most cost first or by
// name, read on page by page)
// - named by its e-mail address like everywhere (`useSubscriptionLabel`: the reader's own list, else the address the row
// carries), below it its owner from the organization's member list, the organization when it holds the record itself, the
// operator's pool or that no member of the organization owns it, the ID on request - its provider, its stored tier, when
// its record was created, its active days and cost, and why it is counted: it belongs to the organization, is assigned
// to it or served its sessions. The tier of each comes from the stored settings (`GET
// /v1/orgs/{org}/costs/value/settings`); the admin chooses it, the choice is saved at once (`PUT
// /v1/orgs/{org}/costs/value/settings`) and the page reads the stored settings and the answer again, so every figure
// stays the hub's. The hub sends the subscriptions to an admin only: every other member is told so, asks for neither and
// finds the sums per tier on the assumptions page. The client cannot read a subscription's plan (it is sealed in the
// record, ADR-1164 section 3), so it suggests no tier.
import '../../../../core/i18n/lazy/value';
import { createContext, useContext, useState } from 'react';
import { useParams } from 'react-router-dom';
import { exactTime } from '../../../../core/calm/time';
import {
  readValueSubscriptions,
  saveValueSettings,
  subscriptionsTarget,
  type Tier,
  type ValueSubscription,
} from '../../../../core/costs/value';
import { requestErrorCode } from '../../../../core/requests/client';
import { providerName } from '../../../../core/subscriptions/subscriptions';
import { FullListPage } from '../../../calm/FullListPage';
import { NameWithId } from '../../../calm/NameWithId';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useReason } from '../../../settings/sections/github/reason';
import { useAppEnv } from '../../../shell/context';
import { useListSorts } from '../../task/work/sorts';
import { useOrgView } from '../../tasks/hooks';
import { PeriodBar, ReadState, StaleFailure, useMoney } from '../parts';
import { useCostList, useCostPeriod } from '../useCosts';
import { QUIET, type SubscriptionLabel, tierName, useDays, useSubscriptionLabel, ValueInfo } from './parts';
import { useOrgAdmin } from './ValueAssumptionsScreen';
import { useStoredSettings, useValueView, valuePath, viewSearch } from './useValue';

/** What a row needs beside its subscription: the organization that counts it, its name, the stored tiers (null while not
 *  read), and the save. */
interface Editing {
  readonly org: string;
  readonly label: (row: ValueSubscription) => SubscriptionLabel;
  readonly tiers: Readonly<Record<string, Tier | null>> | null;
  readonly busy: boolean;
  readonly choose: (subscription: string, tier: Tier | null) => void;
  readonly timeZone: string;
}

/** Provided by the page around its rows. */
const EditingContext = createContext<Editing | null>(null);

/** The value of the select for "no tier". */
const NONE = '';

/** The text why the organization `org` counts a subscription. One it owns counts by the ownership, named with the
 *  sessions it served; a use of the record that also names the organization is never named (ADR-1164 section 5). */
function countedKey({ ownerId, countedBy }: ValueSubscription, org: string): string {
  if (ownerId !== org) return `value.counted.${countedBy}`;
  return countedBy === 'use' ? 'value.counted.owned' : 'value.counted.owned.served';
}

/** One subscription: its name, its provider, the stored tier (a select; it waits while the stored settings are read),
 *  the record's creation, the active days, the cost and why it is counted. */
function SubscriptionRow({ item }: RowProps<ValueSubscription>) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const days = useDays();
  const editing = useContext(EditingContext)!;
  const { title, owner } = editing.label(item);
  // a subscription without a stored row has no tier
  const tier = editing.tiers === null ? null : (editing.tiers[item.subscriptionId] ?? null);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1" data-testid="value.subscription.row">
      <span className="flex min-w-0 flex-col">
        <NameWithId name={title} id={item.subscriptionId} testId="value.subscription.name" />
        <span className={QUIET} data-testid="value.subscription.owner">
          {owner}
        </span>
      </span>
      <span className={QUIET} data-testid="value.subscription.provider">
        {item.provider === null ? t('value.subscription.provider.unknown') : providerName(item.provider)}
      </span>
      <label className="flex min-h-11 items-center gap-2 text-sm">
        <span className={QUIET}>{t('value.col.tier')}</span>
        <select
          className="min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2"
          value={tier ?? NONE}
          disabled={editing.tiers === null || editing.busy}
          onChange={(event) =>
            editing.choose(item.subscriptionId, event.target.value === NONE ? null : (event.target.value as Tier))
          }
          data-testid="value.subscription.tier"
        >
          <option value={NONE}>{tierName(t, null)}</option>
          {/* the plans of the record's provider: the hub refuses any other */}
          {item.offeredTiers.map((value) => (
            <option key={value} value={value}>
              {tierName(t, value)}
            </option>
          ))}
        </select>
      </label>
      <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-4 text-sm">
        <span className={QUIET} data-testid="value.subscription.created">
          {t('value.subscription.created', { time: exactTime(item.createdAt, { locale, timeZone: editing.timeZone }) })}
        </span>
        <span data-testid="value.subscription.days">{days(item.activeDays)}</span>
        <span data-testid="value.subscription.cost">{money(item.costMicroUsd)}</span>
        <span className={QUIET} data-testid="value.subscription.counted">
          {t(countedKey(item, editing.org))}
        </span>
      </span>
    </div>
  );
}

const idOf = (row: ValueSubscription): string => row.subscriptionId;

/** The page keyed by its organization: what was saved or refused for one is not shown for the next. */
export function ValueSubscriptionsScreen() {
  const { org } = useParams() as { org: string };
  return <OrgSubscriptions key={org} org={org} />;
}

function OrgSubscriptions({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const reason = useReason();
  const period = useCostPeriod();
  const { view } = useValueView();
  const admin = useOrgAdmin(org);
  // the hub refuses the list to every member who is no admin: known only once the organization's log is read
  const { state, userId } = useOrgView(org);
  const member = state !== null && userId !== null && !admin;
  // "Reload" and a save keep the rows shown until the new ones are read
  const read = useCostList(
    admin ? period.query : null,
    (query, before) => subscriptionsTarget(org, query, before),
    readValueSubscriptions,
    idOf,
    true,
  );
  const stored = useStoredSettings(org, admin);
  const answer = read.answer;
  const { label, listed } = useSubscriptionLabel(org, read.rows);
  const sorts = useListSorts(
    listed,
    idOf,
    { given: { label: t('value.subscriptions.sort.cost') }, name: (row) => label(row).title },
    { hasMore: read.hasMore, loading: read.loadingMore, failed: read.error !== null, loadMore: read.loadMore },
  );
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const choose = (subscription: string, tier: Tier | null) => {
    setBusy(true);
    setFailed(null);
    setSaved(false);
    saveValueSettings(app.tasks, org, { assignments: [{ subscriptionId: subscription, tier }] })
      .then(
        () => {
          setSaved(true);
          // the settings and the figures are the hub's: read them again
          stored.reload();
          read.reload();
        },
        (error: unknown) => setFailed(requestErrorCode(error)),
      )
      .finally(() => setBusy(false));
  };
  const back = `${valuePath(org)}/assumptions${viewSearch(period.search, view)}`;
  const tiers = stored.answer?.tiers ?? null;
  return (
    <EditingContext.Provider value={{ org, label, tiers, busy, choose, timeZone: answer?.timeZone ?? 'UTC' }}>
      <FullListPage<ValueSubscription>
        title={t('value.subscriptions.title')}
        // what the tier of a subscription decides, behind the (i) of the list
        info={<ValueInfo topic={t('value.subscriptions.title')}>{t('value.subscriptions.intro')}</ValueInfo>}
        back={{ to: back, label: t('value.assumptions.title') }}
        listId="value.subscriptions"
        items={listed}
        getKey={idOf}
        Row={SubscriptionRow}
        rowAttributes={(row) => ({ 'data-subscription': row.subscriptionId, 'data-pool': String(row.pool) })}
        text={(row) => {
          const { title, owner } = label(row);
          return `${title} ${owner} ${providerName(row.provider ?? '')}`;
        }}
        sorts={sorts}
        searchLabel={t('value.subscriptions.search')}
        localSearch
        ready={answer !== null || member}
        page={50}
        hasMore={read.hasMore}
        loading={read.loadingMore}
        failed={read.error !== null}
        onLoadMore={read.loadMore}
        intro={
          <>
            <PeriodBar state={period} bucket={null} refused={read.refused} />
            <StaleFailure read={read} area="value" />
            {admin && <ReadState read={stored} asked area="value.settings" />}
            {saved && (
              <p role="status" className="text-sm text-gray-700" data-testid="value.subscriptions.saved">
                {t('value.saved')}
              </p>
            )}
            {failed !== null && (
              <p
                role="alert"
                className="text-sm text-red-800"
                data-testid="value.subscriptions.failed"
                data-code={failed}
              >
                {t('value.save.failed', { reason: reason(failed) })}
              </p>
            )}
          </>
        }
        empty={
          answer === null && !member ? (
            <ReadState read={read} asked={period.query !== null} area="value" />
          ) : (
            <p className="text-gray-700" data-testid="value.subscriptions.none">
              {t(member ? 'value.subscriptions.admin-only' : 'value.subscriptions.none')}
            </p>
          )
        }
        testId="value.subscriptions.page"
      />
    </EditingContext.Provider>
  );
}
