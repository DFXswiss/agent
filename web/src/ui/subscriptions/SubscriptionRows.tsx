// One subscription on the landing page of "My subscriptions" (rule E-30, KOR-68; calm pages ADR-796): the overview
// level of the presentation whose three levels are on the full list (`SectionList`, `/subscriptions/all`). One line:
// its name (another owner's subscription by its owner or a sentence, its ID behind the copy control: ADR-073,
// ADR-703, ADR-754), whether it can be used in one word, the share that is left as a bar with "net x % free" in the
// locale's format, and the time to its reset (usable) or until it is usable again. A row in the state `needs`
// (`rowState`) says what in its word (its status); with a need it says why in place of the time (the cause of the
// hub's `need`, or of the one the browser builds for a token file that a device read and found not readable), without
// one nothing stands there. A record that asks its owner to act has that one action as a button ("log in now", "check
// now"), a further record that holds no token its login (`rowAction`); its windows, facts and formulas are on the full
// list.
// Every figure is the hub's (`core/subscriptions/summary.ts`).
import { formatPercent } from '../../core/monitoring/units';
import { type RowState, rowAction, rowState } from '../../core/subscriptions/overview-view';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import type { Entry } from '../../core/subscriptions/summary';
import { ActionGroup } from '../calm/ActionGroup';
import { NameWithId } from '../calm/NameWithId';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import type { Tone } from '../calm/tone';
import type { RowProps } from '../lists/WindowedList';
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
  'not-measured': 'neutral',
  usable: 'good',
  unusable: 'bad',
};

export function OverviewRow({ item }: RowProps<OverviewEntry>) {
  const { t, locale, rowName, emailText, sharedText } = useTexts();
  const { row, account } = item.entry;
  const state = rowState(item.entry);
  const figure = account.figure;
  const shared = row.source === 'shared';
  const name = shared ? sharedText(row) : rowName(row);
  // the address of its account, or "e-mail unknown" for an own record that names none (as the full list's row)
  const email = shared ? null : emailText(row);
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
        {email !== null && email !== name && (
          <span
            className="font-normal text-gray-600"
            data-testid="subscriptions.row.email"
            data-known={row.email !== null ? 'yes' : 'no'}
          >
            {email}
          </span>
        )}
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
