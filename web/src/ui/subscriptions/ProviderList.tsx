// The provider rows of "My subscriptions" (KOR-68, after the page "Subscriptions" of the local dashboard): per provider
// a line with the time to the reset, a bar and the used share of the week as the total of all its accounts ("all 9",
// `totalWindows`: the mean of the accounts that measured it, the next reset of them – never the fullest account);
// opened, the 5-hour window, the week and the week per model as such totals, then every account with what it offers
// now (`availabilityOf`: usable, used up until its release, held by the runner – both in the words of the model texts
// –, or stale), its own bar of the tightest active window and the age of its measurement, and the age of the
// provider's newest read. The closed line counts the accounts that are not usable now (used up or held). Nothing
// missing is shown as 0 %. Used by the card of the home page and by the full page.
import { useState } from 'react';
import { SUBSCRIPTION_STATES } from '../../core/credentials/orgQuotas';
import {
  ageParts,
  type Availability,
  availabilityOf,
  FULLEST,
  locks,
  type ProviderGroup,
  type QuotaWindow,
  STALE_MS,
  type SubscriptionRow,
  untilParts,
  usedLevel,
} from '../../core/subscriptions/subscriptions';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';
import '../../core/i18n/lazy/model';
import '../../core/i18n/lazy/subscriptions';

/** Older than this, a measurement is marked old. */
export const OLD_MS = STALE_MS;
/** How often the shown ages and times to a reset move on. */
export const TICK_MS = 30_000;

const LEVEL_CLASS = { ok: 'bg-green-600', warn: 'bg-amber-500', low: 'bg-red-600' } as const;
// One line: name | time to the reset | bar | percent. On a phone the bar takes a second row of its own below the
// three texts, so nothing is squeezed and nothing overflows; from `sm` on the four sit in one row, the columns of every
// line aligned.
const GRID =
  'grid grid-cols-[minmax(0,1fr)_auto_3.5rem] items-center gap-x-2 gap-y-1 sm:grid-cols-[minmax(7rem,14rem)_6.5rem_minmax(4rem,1fr)_4rem] sm:gap-x-3';
/** Lines inside an opened provider start where the name of the provider starts (after the triangle). */
const INDENT = 'pl-5';
/** The text that stands in place of reset, bar and percent. */
const NONE = 'col-span-2 text-sm text-gray-700 sm:col-span-3';
const RESET = 'text-sm whitespace-nowrap text-gray-600';
const USED = 'text-right text-sm tabular-nums';

/** Texts of the area with the time to a reset, the age of a read and the name of a window. */
export function useTexts() {
  const { t, locale } = useI18n();
  const until = (at: number | null, now: number): string => {
    if (at === null) return '';
    const parts = untilParts(at, now);
    return t(`subscriptions.until.${parts.kind}`, { a: parts.a, b: parts.b });
  };
  const age = (at: number, now: number): string => {
    const parts = ageParts(at, now);
    return t(`subscriptions.age.${parts.unit}`, { n: parts.value });
  };
  const windowName = (window: string): string =>
    window === FULLEST
      ? t('subscriptions.fullest')
      : window.startsWith('weekly:')
        ? t('subscriptions.window.model', { model: window.slice('weekly:'.length) })
        : t(`subscriptions.window.${window}`);
  const rowName = (row: SubscriptionRow): string =>
    row.name ?? (row.primary ? t('subscriptions.own') : (row.email ?? t('subscriptions.unnamed')));
  return { t, locale, until, age, windowName, rowName };
}

export const percent = (used: number): string => `${Math.round(used * 10) / 10}%`;

export function Bar({
  used,
  label,
  testId,
  muted = false,
}: {
  readonly used: number;
  readonly label: string;
  readonly testId: string;
  /** A reading too old to tell what is free now, or an account the runner holds back: the bar is grey, never green. */
  readonly muted?: boolean;
}) {
  const level = usedLevel(used);
  return (
    <span
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.min(Math.round(used), 100)}
      aria-label={label}
      className="order-last col-span-3 block h-2.5 w-full overflow-hidden rounded bg-gray-200 sm:order-none sm:col-span-1"
      data-testid={testId}
      data-level={level}
      data-muted={muted ? 'yes' : 'no'}
    >
      <span
        className={`block h-full ${muted ? 'bg-gray-400' : LEVEL_CLASS[level]}`}
        style={{ width: `${Math.min(used, 100)}%` }}
      />
    </span>
  );
}

const NOW_CLASS = {
  usable: 'text-gray-600',
  limited: 'font-semibold text-red-800',
  held: 'font-semibold text-red-800',
  stale: 'font-semibold text-amber-800',
} as const;

/** The line under an account's name that says what it offers now. A used-up account says it in the words of the
 *  model texts ("used up", "used up until 14:05"), followed by the used-up window when one locks it; a held one with
 *  the state text of the section "Model access and quotas" ("blocked", "briefly deferred", "not used"). */
function NowLine({ head }: { readonly head: Availability }) {
  const { t, windowName } = useTexts();
  const clock = useClock();
  let text: string;
  if (head.state === 'usable') text = t('subscriptions.now.usable', { window: windowName(head.window.window) });
  else if (head.state === 'stale') text = t('subscriptions.now.stale');
  else if (head.state === 'held')
    text = t(
      (SUBSCRIPTION_STATES as readonly string[]).includes(head.reason)
        ? `model.org.state.${head.reason}`
        : 'model.org.state.unknown',
    );
  else {
    text =
      head.release === null
        ? t('model.switch.cause.exhausted')
        : t('model.switch.cause.exhausted.until', { time: clock(head.release) });
    if (head.window !== null && locks(head.window)) text += ` · ${windowName(head.window.window)}`;
  }
  return (
    <span className={`block ${NOW_CLASS[head.state]}`} data-testid="subscriptions.account.now" data-state={head.state}>
      {text}
    </span>
  );
}

function Line({
  name,
  window,
  now,
  testId,
}: {
  readonly name: string;
  readonly window: QuotaWindow;
  readonly now: number;
  readonly testId: string;
}) {
  const { until } = useTexts();
  return (
    <div className={`${GRID} py-0.5`} data-testid={testId}>
      <span className={`${INDENT} truncate text-sm`}>{name}</span>
      <span className={RESET}>{until(window.resetsAt, now)}</span>
      <Bar used={window.usedPercent} label={name} testId={`${testId}.bar`} />
      <span className={USED}>{percent(window.usedPercent)}</span>
    </div>
  );
}

function Account({ row, now }: { readonly row: SubscriptionRow; readonly now: number }) {
  const { t, age, until, rowName } = useTexts();
  const head = availabilityOf(row, now);
  const shown = head?.window ?? null;
  const read = row.reading?.fetchedAt ?? null;
  const name = rowName(row);
  const old = read !== null && now - read > OLD_MS;
  return (
    <li className={`${GRID} py-1`} data-testid="subscriptions.account" data-key={row.key} data-status={row.status}>
      <span className={`${INDENT} min-w-0 text-sm [overflow-wrap:anywhere]`}>
        <span className="font-medium">{name}</span>
        {row.email !== null && <span className="text-gray-600"> {row.email}</span>}
        {read !== null && (
          <span
            className={`block ${old ? 'font-semibold text-red-800' : 'text-gray-600'}`}
            data-testid="subscriptions.account.age"
            data-old={old ? 'yes' : 'no'}
          >
            {t('subscriptions.recorded', { age: age(read, now) })}
            {row.source === 'operator' ? ` · ${t('subscriptions.by.file')}` : ` · ${t('subscriptions.by.device')}`}
          </span>
        )}
        {head !== null && <NowLine head={head} />}
      </span>
      {/* a held account without an active window shows only its status, like an account without a state */}
      {head === null || (head.state === 'held' && shown === null) ? (
        <span className={NONE} data-testid="subscriptions.account.none">
          {row.status === 'logged_in' || row.status === 'measured'
            ? t('subscriptions.not-measured')
            : t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })}
        </span>
      ) : shown === null ? (
        <span className={NONE} data-testid="subscriptions.account.none">
          {head.state !== 'limited'
            ? t('subscriptions.now.reset')
            : head.release === null
              ? t('subscriptions.now.release-unknown')
              : until(head.release, now)}
        </span>
      ) : (
        <>
          {/* a used-up account frees up at its release, which may differ from the reset of the window shown */}
          <span className={RESET} data-testid="subscriptions.account.reset">
            {until(head.state === 'limited' ? head.release : shown.resetsAt, now)}
          </span>
          <Bar
            used={shown.usedPercent}
            label={name}
            testId="subscriptions.account.bar"
            muted={head.state === 'stale' || head.state === 'held'}
          />
          <span className={USED} data-testid="subscriptions.account.used">
            {percent(shown.usedPercent)}
          </span>
        </>
      )}
    </li>
  );
}

function Provider({
  group,
  now,
  detailed,
}: {
  readonly group: ProviderGroup;
  readonly now: number;
  readonly detailed: boolean;
}) {
  const { t, age, until, windowName } = useTexts();
  const [open, setOpen] = useState(false);
  const shown = detailed || open;
  const measured = group.rows.some((row) => row.reading !== null);
  // the total is a mean: a used-up or held account would hide in it, so the line says how many are not usable now
  const unusable = group.rows.filter((row) => {
    const state = availabilityOf(row, now)?.state;
    return state === 'limited' || state === 'held';
  }).length;
  // the line stands for every account of the provider, never for one of them (an account may carry its name)
  const total =
    group.rows.length === 1 ? t('subscriptions.total.one') : t('subscriptions.total.many', { n: group.rows.length });
  return (
    <details
      open={shown}
      onToggle={(event) => {
        // while "detailed" opens every provider, the user's own choice stays as it was
        if (!detailed) setOpen(event.currentTarget.open);
      }}
      className="group border-b border-gray-200 last:border-b-0"
      data-testid="subscriptions.provider"
      data-provider={group.provider}
    >
      <summary
        className={`${GRID} min-h-11 cursor-pointer list-none py-1.5 [&::-webkit-details-marker]:hidden`}
        data-testid="subscriptions.provider.summary"
      >
        <span className="flex min-w-0 items-center gap-2">
          <span aria-hidden="true" className="w-3 shrink-0 text-xs text-gray-600 group-open:rotate-90">
            ▶
          </span>
          <span className="truncate font-semibold">{group.name}</span>
          <span className="shrink-0 text-xs text-gray-600" data-testid="subscriptions.provider.total">
            {total}
          </span>
          {unusable > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid="subscriptions.provider.unusable">
              {t('subscriptions.unusable', { n: unusable })}
            </span>
          )}
          {group.headlineAt !== null && now - group.headlineAt > OLD_MS && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid="subscriptions.provider.old">
              {t('subscriptions.old', { age: age(group.headlineAt, now) })}
            </span>
          )}
        </span>
        {group.headline === null ? (
          <span className={NONE} data-testid="subscriptions.provider.none">
            {t(measured ? 'subscriptions.no-data' : 'subscriptions.not-measured')}
          </span>
        ) : (
          <>
            <span className={RESET} data-testid="subscriptions.provider.reset">
              {until(group.headline.resetsAt, now)}
            </span>
            <Bar
              used={group.headline.usedPercent}
              label={`${group.name} – ${total}`}
              testId="subscriptions.provider.bar"
            />
            <span className={`${USED} font-semibold`} data-testid="subscriptions.provider.used">
              {percent(group.headline.usedPercent)}
            </span>
          </>
        )}
      </summary>
      {shown && (
        <div className="flex flex-col pb-3" data-testid="subscriptions.provider.details">
          {group.windows.map((window) => (
            <Line
              key={window.window}
              name={windowName(window.window)}
              window={window}
              now={now}
              testId={`subscriptions.window.${window.window}`}
            />
          ))}
          <h3 className={`${INDENT} pt-3 pb-1 text-sm font-semibold`}>{t('subscriptions.accounts')}</h3>
          <ul className="flex flex-col">
            {group.rows.map((row) => (
              <Account key={row.key} row={row} now={now} />
            ))}
          </ul>
          {group.newest !== null && (
            <span className={`${INDENT} pt-2 text-sm text-gray-600`} data-testid="subscriptions.provider.recorded">
              {t('subscriptions.recorded', { age: age(group.newest, now) })}
            </span>
          )}
        </div>
      )}
    </details>
  );
}

export function ProviderList({
  groups,
  now,
  detailed = false,
}: {
  readonly groups: readonly ProviderGroup[];
  readonly now: number;
  readonly detailed?: boolean;
}) {
  return (
    <div
      className="flex min-w-0 flex-col rounded border border-gray-200 bg-white px-2 sm:px-3"
      data-testid="subscriptions.providers"
    >
      {groups.map((group) => (
        <Provider key={group.provider} group={group} now={now} detailed={detailed} />
      ))}
    </div>
  );
}
