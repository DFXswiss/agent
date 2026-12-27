// One subscription on the landing page of "My subscriptions" (rule E-30, KOR-68; calm pages ADR-796): the overview
// level of the presentation whose three levels are on the full list (`SectionList`, `/subscriptions/all`). One line:
// its e-mail address (every row alike, another owner's subscription too, its ID behind the copy control: owner order
// of 2026-12-23, `title` of `texts.ts`), whether it can be used in one word, the share that is left as a bar with "net x % free" in the
// locale's format, and the time to its reset (usable) or until it is usable again. A row in the state `needs`
// (`rowState`) says what in its word (its status); with a need it says why in place of the time (the cause of the
// hub's `need`, or of the one the browser builds for a token file that a device read and found not readable), without
// one nothing stands there. A row whose newest measurement failed says so below its name with why, also beside its
// reading, which stays. A record that asks its owner to act has that one action as a button ("log in now", "check
// now"), a further record that holds no token its login (`rowAction`); its windows, facts and formulas are on the full
// list. Every figure is the hub's (`core/subscriptions/summary.ts`).
import { formatPercent } from '../../core/monitoring/units';
import { measurementFailed, type RowState, rowAction, rowState } from '../../core/subscriptions/overview-view';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import type { Entry } from '../../core/subscriptions/summary';
import '../../core/i18n/lazy/calm';
import { ActionGroup } from '../calm/ActionGroup';
import { Meter } from '../calm/Meter';
import { NameWithId } from '../calm/NameWithId';
import type { Column } from '../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../calm/RowMenu';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import type { Tone } from '../calm/tone';
import type { RowProps } from '../lists/WindowedList';
import { AddressNote } from './AddressOutcomes';
import { Bar } from './ProviderList';
import { useTexts } from './texts';

/** One row of the overview. */
export interface OverviewEntry {
  readonly entry: Entry;
  /** The clock of the page. */
  readonly now: number;
  /** Opens the login of the subscription on the page. */
  readonly onLogin: (row: SubscriptionRow) => void;
}

export const overviewKey = (item: OverviewEntry): string => item.entry.row.key;

export const overviewAttributes = (item: OverviewEntry) => ({
  'data-key': item.entry.row.key,
  'data-status': item.entry.row.status,
  'data-state': rowState(item.entry),
});

const STATE_TONE: Readonly<Record<RowState, Tone>> = {
  unverifiable: 'bad',
  view: 'neutral',
  needs: 'bad',
  'no-data': 'neutral',
  failed: 'warn',
  usable: 'good',
  unusable: 'bad',
};

/** The words and the tone of a row's state (a ring with its word): what it needs in its status' words, else usable or
 *  not, else what it is (view only, no data, measurement failed). */
export function useRowState(): (entry: Entry) => {
  readonly label: string;
  readonly tone: Tone;
  readonly state: RowState;
} {
  const { t } = useTexts();
  return (entry) => {
    const { row } = entry;
    const state = rowState(entry);
    // the platform logs it in again by itself: it is at work, nothing is wrong yet
    const tone = state === 'needs' && row.status === 'renewing' ? 'busy' : STATE_TONE[state];
    const label =
      state === 'needs'
        ? t(`subscriptions.status.${row.status}`)
        : state === 'usable' || state === 'unusable'
          ? t(`subscriptions.state.${state}`)
          : t(`subscriptions.row.${state}`);
    return { label, tone, state };
  };
}

/** Why the newest measurement of a row failed (`account.failure`), below its name, also beside its reading
 *  (`measurementFailed`); else nothing. */
function RowFailure({ item }: { readonly item: OverviewEntry }) {
  const { failureLine } = useTexts();
  if (!measurementFailed(item.entry)) return null;
  return (
    <span className="basis-full text-sm font-normal text-gray-700" data-testid="subscriptions.row.failure">
      {failureLine(item.entry.account.failure, item.now)}
    </span>
  );
}

/** The columns of the card table "Subscriptions" of the landing page (the prototype's `subTable`): the subscription
 *  (title), its state as a ring with its word - the ones that wait for their owner's login or check say so here -,
 *  the hub's share left as the design's meter, the time to its reset or until it is usable again, and the row menu
 *  with the one action the record asks its owner for and, for a shared one, "Copy ID". Every column orders the rows
 *  the page holds; without a choice they stand in the hub's order (least free first). */
export function useOverviewColumns(): Column<OverviewEntry>[] {
  const { t, locale, title, detail } = useTexts();
  const stateOf = useRowState();
  return [
    {
      id: 'name',
      header: t('subscriptions.col.name'),
      kind: 'title',
      sortable: true,
      cell: (item) => {
        const { row } = item.entry;
        // the address (`title`), then the own name or use as its second line (`detail`)
        const name = title(row);
        const more = detail(row);
        // below it, why its newest measurement failed (`RowFailure`) and why its address was not stored for the members
        // by this page's writes (`AddressNote`)
        return (
          <span className="flex min-w-0 flex-wrap items-center gap-x-2 [overflow-wrap:anywhere]">
            <span data-testid="subscriptions.row.name">{name}</span>
            {more !== null && more !== name && (
              <span className="font-normal text-gray-600" data-testid="subscriptions.row.detail">
                {more}
              </span>
            )}
            <RowFailure item={item} />
            <AddressNote id={row.key} testId="subscriptions.row.address" />
          </span>
        );
      },
      sortValue: ({ entry }) => title(entry.row),
    },
    {
      id: 'state',
      header: t('subscriptions.col.state'),
      kind: 'status',
      sortable: true,
      cell: ({ entry }) => {
        const { label, tone } = stateOf(entry);
        return <StateLabel label={label} tone={tone} testId="subscriptions.row.state" />;
      },
      sortValue: ({ entry }) => stateOf(entry).label,
    },
    {
      id: 'free',
      header: t('subscriptions.col.free'),
      kind: 'num',
      sortable: true,
      cell: ({ entry }) => {
        const figure = entry.account.figure;
        if (figure === null) return null;
        const name = title(entry.row);
        return (
          <span data-testid="subscriptions.row.free" data-free={figure.freePercent}>
            <Meter
              value={Math.round(figure.freePercent)}
              max={100}
              label={t('subscriptions.row.bar', { name })}
              testId="subscriptions.row.bar"
            />
            <span className="sr-only">
              {t('subscriptions.net', { p: formatPercent(figure.freePercent / 100, locale) })}
            </span>
          </span>
        );
      },
      sortValue: ({ entry }) => entry.account.figure?.freePercent ?? null,
    },
    {
      id: 'when',
      header: t('subscriptions.col.when'),
      kind: 'time',
      sortable: true,
      cell: (item) => <RowWhen item={item} />,
      sortValue: ({ entry }) => entry.account.figure?.at ?? null,
    },
    {
      id: 'menu',
      header: t('subscriptions.col.actions'),
      kind: 'menu',
      cell: (item) => <RowActions item={item} />,
    },
  ];
}

/** The time of a row: why it needs something (the cause of the hub's need), else when it resets or is usable again. */
function RowWhen({ item }: { readonly item: OverviewEntry }) {
  const { t } = useTexts();
  const { row, account } = item.entry;
  const state = rowState(item.entry);
  const figure = account.figure;
  return (
    <span className="min-w-0" data-testid="subscriptions.row.when">
      {state === 'needs' && row.need !== null && t(`subscriptions.cause.${row.need.cause}`)}
      {state !== 'needs' && figure !== null && figure.at !== null && (
        <>
          <span className="sr-only">
            {t(figure.usable || state === 'view' ? 'subscriptions.row.resets' : 'subscriptions.row.again')}{' '}
          </span>
          <TimeLabel at={figure.at} variant="until" now={item.now} />
        </>
      )}
      {figure !== null && figure.at === null && state === 'unusable' && t('subscriptions.again.open')}
    </span>
  );
}

/** The row menu: the one action the record asks its owner for ("Log in now", "Check now") and, for a shared
 *  subscription, "Copy ID" (its ID is never shown beside its name). */
function RowActions({ item }: { readonly item: OverviewEntry }) {
  const { t, title } = useTexts();
  const { row } = item.entry;
  const action = rowAction(row);
  const shared = row.source === 'shared';
  const items: RowMenuItem[] = [];
  if (action !== null)
    items.push({
      id: action,
      label: t(action === 'check' ? 'subscriptions.row.check' : 'subscriptions.login'),
      onSelect: () => item.onLogin(row),
      testId: 'subscriptions.row.login',
    });
  if (shared)
    items.push({
      id: 'copy-id',
      label: t('calm.copy-id'),
      onSelect: () => void navigator.clipboard.writeText(row.key).catch(() => undefined),
      testId: 'subscriptions.row.copy-id',
    });
  return <RowMenu name={title(row)} items={items} testId="subscriptions.row.actions" />;
}

export function OverviewRow({ item }: RowProps<OverviewEntry>) {
  const { t, locale, title, detail } = useTexts();
  const { row, account } = item.entry;
  const state = rowState(item.entry);
  const figure = account.figure;
  const shared = row.source === 'shared';
  // the address (`title`) and the own name or use as its second line (as the full list's row)
  const name = title(row);
  const more = detail(row);
  const action = rowAction(row);
  // the platform logs it in again by itself: it is at work, nothing is wrong yet
  const tone = state === 'needs' && row.status === 'renewing' ? 'busy' : STATE_TONE[state];
  const label =
    state === 'needs'
      ? t(`subscriptions.status.${row.status}`)
      : state === 'usable' || state === 'unusable'
        ? t(`subscriptions.state.${state}`)
        : t(`subscriptions.row.${state}`);
  return (
    <div
      className="grid min-w-0 grid-cols-1 items-center gap-x-4 md:grid-cols-[minmax(0,4fr)_minmax(0,2fr)_minmax(10rem,4fr)_minmax(0,3fr)_auto]"
      data-testid="subscriptions.row"
    >
      <span className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-1 font-medium [overflow-wrap:anywhere]">
        {shared ? <NameWithId name={name} id={row.key} testId="subscriptions.row.name" /> : name}
        {more !== null && more !== name && (
          <span className="font-normal text-gray-600" data-testid="subscriptions.row.detail">
            {more}
          </span>
        )}
        <RowFailure item={item} />
        <AddressNote id={row.key} testId="subscriptions.row.address" />
      </span>
      <StateLabel label={label} tone={tone} testId="subscriptions.row.state" />
      {figure === null ? (
        <span />
      ) : (
        <span className="flex min-w-0 items-center gap-2">
          {/* the bar of the three levels (`Bar`): one look of a share left on the landing page and on the full list */}
          <Bar
            free={figure.freePercent}
            label={t('subscriptions.row.bar', { name })}
            testId="subscriptions.row.bar"
            inline
          />
          <span className="shrink-0 text-sm tabular-nums text-gray-700" data-testid="subscriptions.row.free">
            {t('subscriptions.net', { p: formatPercent(figure.freePercent / 100, locale) })}
          </span>
        </span>
      )}
      <span className="min-w-0 text-sm text-gray-700" data-testid="subscriptions.row.when">
        {/* a row in the state `needs` says why when it has a need (its cause), not when it resets */}
        {state === 'needs' && row.need !== null && t(`subscriptions.cause.${row.need.cause}`)}
        {state !== 'needs' && figure !== null && figure.at !== null && (
          <>
            {t(figure.usable || state === 'view' ? 'subscriptions.row.resets' : 'subscriptions.row.again')}{' '}
            <TimeLabel at={figure.at} variant="until" now={item.now} />
          </>
        )}
        {figure !== null && figure.at === null && state === 'unusable' && t('subscriptions.again.open')}
      </span>
      {action === null ? (
        <span />
      ) : (
        <ActionGroup
          primary={{
            id: action,
            label: t(action === 'check' ? 'subscriptions.row.check' : 'subscriptions.login'),
            onSelect: () => item.onLogin(row),
            testId: 'subscriptions.row.login',
          }}
          testId="subscriptions.row.actions"
        />
      )}
    </div>
  );
}
