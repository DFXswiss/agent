// The subscriptions of "My subscriptions" in three levels (rule E-30, KOR-68, ADR-091 section 3; 2026-11-30: "ganz oben
// total nutzbar, zum beispiel 10 Abos, netto 30% noch frei / dann klick ich drauf und ich sehe die info pro abo / dann
// klick ich drauf und ich sehe die details mit 5h und 7d aufschlüsselung"). Everything shows what is LEFT ("free"),
// coloured by it.
// 1. Per provider ONE line: how many subscriptions ("10 subscriptions"), "net 30% free" with a bar – the mean of the
//    one figure of its subscriptions (`providerGroups`, `accountFree`: per subscription the product of its counted
//    windows; unreadable ones counted apart, one only to look at not counted) –, "usable now: x of y" and the next
//    release (both without the ones only to look at, which are counted apart as "n view only").
// 2. A click opens the list of its subscriptions: per subscription ONE line – its name, "usable" or "not usable", when
//    it is usable again (not usable) or its tightest window resets (usable) as time of day and time to it, a bar and
//    "net x% free" (0 % while it cannot be used). One only to look at ("measure only", `viewOnly`) carries the mark
//    "view only" in place of "usable", with what is left and when it resets; it is never red. One that does not verify
//    (`unverifiable`, ADR-082 section 9.14) is named "not verifiable" with its code and why – never a nameless usable
//    subscription – and is in no total of the first level (counted apart as "n not verifiable").
// 3. A click on a subscription opens its details: the counted windows one by one (5 hours, week; a token file its
//    binding one), each with what is left, a bar and its reset as time of day and time to it, and the source and age of
//    its measurement.
// Nothing missing is shown as 0 %. Used by the card of the home page and by the full page.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { freePercent } from '../../core/credentials/quotas';
import {
  accountFree,
  type AccountFree,
  ageParts,
  asksOwner,
  countedWindows,
  freeLevel,
  FULLEST,
  loginPath,
  type ProviderGroup,
  type QuotaWindow,
  type SubscriptionRow,
  unverifiable,
  untilParts,
  viewOnly,
} from '../../core/subscriptions/subscriptions';
import { useI18n } from '../i18n';
import { useClock } from '../settings/sections/model-quotas/summary';
import '../../core/i18n/lazy/subscriptions';

/** Older than this, a measurement is marked old. */
export const OLD_MS = 60 * 60 * 1000;
/** How often the shown ages and times to a reset move on. */
export const TICK_MS = 30_000;

const LEVEL_CLASS = { ok: 'bg-green-600', warn: 'bg-amber-500', low: 'bg-red-600' } as const;
// One line: texts | bar | share left. On a phone the bar takes a second row of its own below the texts, so nothing is
// squeezed and nothing overflows; from `sm` on the three sit in one row, the columns of every line aligned.
const GRID =
  'grid grid-cols-[minmax(0,1fr)_6.5rem] items-center gap-x-2 gap-y-1 sm:grid-cols-[minmax(10rem,1fr)_minmax(4rem,14rem)_7.5rem] sm:gap-x-3';
/** A clickable line: a full touch target, no marker of the browser. */
const SUMMARY = 'min-h-11 cursor-pointer list-none [&::-webkit-details-marker]:hidden';
/** The text that stands in place of bar and share. */
const NONE = 'text-sm text-gray-700 sm:col-span-2';
const FREE = 'text-right text-sm whitespace-nowrap tabular-nums';
const TRIANGLE = 'w-3 shrink-0 text-xs text-gray-600';

/** Texts of the area with the time to a reset, the age of a read and the name of a window. */
export function useTexts() {
  const { t, locale } = useI18n();
  // the release time as the section "Model access and quotas" writes it (ADR-081 section 6)
  const clock = useClock();
  const until = (at: number, now: number): string => {
    const parts = untilParts(at, now);
    return t(`subscriptions.until.${parts.kind}`, { a: parts.a, b: parts.b });
  };
  /** A release time: the time of day (with the date when it is not today) and the time until it. */
  const release = (key: string, at: number, now: number): string => t(key, { at: clock(at), in: until(at, now) });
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
    unverifiable(row)
      ? t('subscriptions.unverifiable.name')
      : (row.name ?? (row.primary ? t('subscriptions.own') : (row.email ?? t('subscriptions.unnamed'))));
  /** A share left as text: "82% free". */
  const freeText = (free: number): string => t('subscriptions.free', { p: percent(free) });
  /** The one figure as text: "net 30% free". */
  const netText = (free: number): string => t('subscriptions.net', { p: percent(free) });
  /** How long something has lasted: "for 13 h". */
  const since = (at: number, now: number): string => {
    const parts = ageParts(at, now);
    return t(`subscriptions.since.${parts.unit}`, { n: parts.value });
  };
  return { t, locale, until, release, age, windowName, rowName, freeText, netText, since };
}

/** Opens the login of a subscription where it is shown (the full page); without it the line links to it. */
export type OnLogin = (row: SubscriptionRow) => void;

/**
 * What a subscription that needs something shows instead of "not readable" (2026-12-01): what is to be done, the button
 * to it and since when – "Login needed – log in now · for 13 h" – and below why (the cause, what stops the platform).
 * The platform at work (`renewing`) has no button. Used by the provider list (card and page), the table and the home
 * page's "Needs your decision".
 */
export function NeedLine({
  row,
  now,
  onLogin,
}: {
  readonly row: SubscriptionRow;
  readonly now: number;
  readonly onLogin?: OnLogin;
}) {
  const { t, since } = useTexts();
  const need = row.need;
  if (need === null) return null;
  const action = row.status === 'check_needed' ? 'check' : 'login';
  const label = t(`subscriptions.action.${action}`);
  // a token file is replaced by the operator on the device: no login here
  const asking = asksOwner(row.status) && row.source === 'record';
  return (
    <span className="flex min-w-0 flex-col" data-testid="subscriptions.need" data-status={row.status}>
      <span>
        <span className="font-semibold text-red-800" data-testid="subscriptions.need.status">
          {t(`subscriptions.status.${row.status}`)}
        </span>
        {asking && (
          <>
            {' – '}
            {onLogin === undefined ? (
              <Link
                to={loginPath(row)}
                className="font-semibold text-blue-800 underline"
                data-testid="subscriptions.need.action"
              >
                {label}
              </Link>
            ) : (
              <button
                type="button"
                className="font-semibold text-blue-800 underline"
                onClick={(event) => {
                  // inside a <summary>: the click logs in, it does not open or close the details
                  event.preventDefault();
                  onLogin(row);
                }}
                data-testid="subscriptions.need.action"
              >
                {label}
              </button>
            )}
          </>
        )}
        <span className="text-gray-700" data-testid="subscriptions.need.since">
          {' · '}
          {since(need.since, now)}
        </span>
      </span>
      <span className="text-xs text-gray-700" data-testid="subscriptions.need.why">
        {t(`subscriptions.cause.${need.cause}`)} · {t(`subscriptions.blocker.${need.blocker ?? 'none'}`)}
      </span>
    </span>
  );
}

/**
 * Why a subscription is "not verifiable" (ADR-082 section 9.14): its code, that it is never usable and offered to no
 * session, and what the error catalog (06-web.md section 2.5) says about that code – for `author_not_writer` the one
 * step that re-signs a record a replaced agent of the user wrote last. Nothing for any other subscription. Used by the
 * provider list and the table.
 */
export function UnverifiableLine({ row }: { readonly row: SubscriptionRow }) {
  const { t, error } = useI18n();
  if (!unverifiable(row)) return null;
  const code = row.code ?? '';
  const reason = error(code);
  return (
    <span className="flex min-w-0 flex-col" data-testid="subscriptions.unverifiable" data-code={code}>
      <span className="font-semibold text-red-800" data-testid="subscriptions.unverifiable.status">
        {t('subscriptions.status.unverifiable', { code })}
      </span>
      <span className="text-xs text-gray-700" data-testid="subscriptions.unverifiable.why">
        {t('subscriptions.unverifiable.hint')} {reason.body} {reason.action}
      </span>
    </span>
  );
}

export const percent = (share: number): string => `${Math.round(share * 10) / 10}%`;

/** A bar of the share LEFT: filled as far as something is left, coloured by it. */
export function Bar({
  free,
  label,
  testId,
  minor = false,
}: {
  readonly free: number;
  readonly label: string;
  readonly testId: string;
  /** A detail of the third level: thinner. */
  readonly minor?: boolean;
}) {
  const { freeText } = useTexts();
  const level = freeLevel(free);
  const shown = Math.min(Math.max(free, 0), 100);
  return (
    <span
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(shown)}
      aria-valuetext={freeText(free)}
      aria-label={label}
      className={`order-last col-span-2 block ${minor ? 'h-1.5' : 'h-2.5'} w-full overflow-hidden rounded bg-gray-200 sm:order-none sm:col-span-1`}
      data-testid={testId}
      data-level={level}
    >
      <span className={`block h-full ${LEVEL_CLASS[level]}`} style={{ width: `${shown}%` }} />
    </span>
  );
}

/** "usable" or "not usable" and when (module comment): the text of the one figure of a subscription. One only to look
 *  at (`only`, `viewOnly`) is never "usable": its time is when its quota resets. */
export function useWhen() {
  const { t, release } = useTexts();
  return (figure: AccountFree, now: number, only = false): string =>
    figure.at === null
      ? figure.usable || only
        ? ''
        : t('subscriptions.again.open')
      : release(figure.usable || only ? 'subscriptions.resets' : 'subscriptions.again', figure.at, now);
}

/** The mark of a subscription only to look at ("measure only", `viewOnly`): shown, never used, never counted. */
export function ViewOnlyMark({ testId }: { readonly testId: string }) {
  const { t } = useTexts();
  return (
    <span
      className="inline-block rounded border border-gray-500 bg-gray-100 px-1.5 text-xs font-semibold whitespace-nowrap text-gray-800"
      title={t('subscriptions.view-only.hint')}
      data-testid={testId}
    >
      {t('subscriptions.view-only')}
    </span>
  );
}

/** Level 3: one counted window of a subscription with what is left and its reset. */
function AccountWindow({
  account,
  window,
  now,
}: {
  readonly account: string;
  readonly window: QuotaWindow;
  readonly now: number;
}) {
  const { t, release, windowName, freeText } = useTexts();
  const free = freePercent(window.usedPercent, window.resetsAt, now);
  const name = windowName(window.window);
  return (
    <div className={`${GRID} py-0.5 text-sm`} data-testid="subscriptions.account.window" data-window={window.window}>
      <span className="flex min-w-0 flex-col pl-10">
        <span>{name}</span>
        <span className="text-xs text-gray-600" data-testid="subscriptions.account.reset">
          {window.resetsAt === null
            ? ''
            : window.resetsAt <= now
              ? t('subscriptions.until.due')
              : release('subscriptions.resets', window.resetsAt, now)}
        </span>
      </span>
      <Bar free={free} label={`${account} – ${name}`} testId="subscriptions.account.window.bar" minor />
      <span className={FREE} data-testid="subscriptions.account.window.free">
        {freeText(free)}
      </span>
    </div>
  );
}

/** Level 2: one subscription – its line, and opened (level 3) its windows and its measurement. */
function Account({
  row,
  now,
  onLogin,
}: {
  readonly row: SubscriptionRow;
  readonly now: number;
  readonly onLogin?: OnLogin;
}) {
  const { t, age, rowName, netText } = useTexts();
  const when = useWhen();
  const [open, setOpen] = useState(false);
  const figure = accountFree(row, now);
  const windows = countedWindows(row.reading?.windows ?? []);
  const read = row.reading?.fetchedAt ?? null;
  const name = rowName(row);
  // a subscription that needs something says since when itself (`NeedLine`), never "old"
  const old = read !== null && now - read > OLD_MS && row.need === null;
  // one only to look at is never "usable" and never red: it shows what is left and when it resets
  const only = viewOnly(row);
  // one that does not verify is never usable either: it says so, with why (ADR-082 section 9.14)
  const notVerifiable = unverifiable(row);
  return (
    <li
      data-testid="subscriptions.account"
      data-key={row.key}
      data-status={row.status}
      data-usable={
        only ? 'view-only' : notVerifiable ? 'unverifiable' : figure === null ? 'unknown' : figure.usable ? 'yes' : 'no'
      }
      data-exhausted={row.usage?.state === 'exhausted' ? 'yes' : 'no'}
      data-view-only={only ? 'yes' : 'no'}
    >
      <details
        className="group/account"
        onToggle={(event) => setOpen(event.currentTarget.open)}
        data-testid="subscriptions.account.details"
      >
        <summary
          className={`${GRID} ${SUMMARY} rounded py-1 ${only ? 'bg-gray-100' : figure !== null && !figure.usable ? 'bg-red-50' : ''}`}
          data-testid="subscriptions.account.summary"
        >
          <span className="flex min-w-0 items-start gap-x-2 pl-5 text-sm">
            <span aria-hidden="true" className={`${TRIANGLE} pt-0.5 group-open/account:rotate-90`}>
              ▶
            </span>
            <span className="flex min-w-0 flex-col [overflow-wrap:anywhere]">
              <span>
                <span className="font-medium">{name}</span>
                {row.email !== null && <span className="text-gray-600"> {row.email}</span>}
                {only && (
                  <>
                    {' '}
                    <ViewOnlyMark testId="subscriptions.account.view-only" />
                  </>
                )}
                {old && read !== null && (
                  <span className="font-semibold text-red-800" data-testid="subscriptions.account.old">
                    {' '}
                    · {t('subscriptions.old', { age: age(read, now) })}
                  </span>
                )}
              </span>
              {figure !== null && only && (
                <span className="text-gray-700" data-testid="subscriptions.account.when">
                  {when(figure, now, true)}
                </span>
              )}
              {figure !== null && !only && (
                <span>
                  <span
                    className={`font-semibold ${figure.usable ? 'text-green-800' : 'text-red-800'}`}
                    data-testid="subscriptions.account.state"
                  >
                    {t(figure.usable ? 'subscriptions.state.usable' : 'subscriptions.state.unusable')}
                  </span>{' '}
                  <span
                    className={figure.usable ? 'text-gray-700' : 'font-semibold text-red-800'}
                    data-testid="subscriptions.account.when"
                  >
                    {when(figure, now)}
                  </span>
                </span>
              )}
              <NeedLine row={row} now={now} {...(onLogin !== undefined && { onLogin })} />
              <UnverifiableLine row={row} />
            </span>
          </span>
          {figure === null ? (
            <span className={NONE} data-testid="subscriptions.account.none">
              {!notVerifiable && (windows.length > 0 || row.need !== null)
                ? t('subscriptions.no-data')
                : row.status === 'logged_in' || row.status === 'measured'
                  ? t('subscriptions.not-measured')
                  : t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })}
            </span>
          ) : (
            <>
              <Bar free={figure.freePercent} label={name} testId="subscriptions.account.bar" />
              <span className={`${FREE} font-semibold`} data-testid="subscriptions.account.free">
                {netText(figure.freePercent)}
              </span>
            </>
          )}
        </summary>
        {open && (
          <div className="flex flex-col pb-2" data-testid="subscriptions.account.windows">
            {windows.map((window) => (
              <AccountWindow key={window.window} account={name} window={window} now={now} />
            ))}
            {read !== null && (
              <span
                className={`pt-1 pl-10 text-xs ${old ? 'font-semibold text-red-800' : 'text-gray-600'}`}
                data-testid="subscriptions.account.age"
                data-old={old ? 'yes' : 'no'}
              >
                {t('subscriptions.recorded', { age: age(read, now) })}
                {row.source === 'operator' ? ` · ${t('subscriptions.by.file')}` : ` · ${t('subscriptions.by.device')}`}
              </span>
            )}
          </div>
        )}
      </details>
    </li>
  );
}

/** Level 1: one provider – its line, and opened (level 2) the list of its subscriptions. */
function Provider({
  group,
  now,
  onLogin,
}: {
  readonly group: ProviderGroup;
  readonly now: number;
  readonly onLogin?: OnLogin;
}) {
  const { t, age, release, netText } = useTexts();
  const [open, setOpen] = useState(false);
  const measured = group.rows.some((row) => row.reading !== null);
  // the line stands for every subscription of the provider, never for one of them (one may carry its name)
  const total =
    group.rows.length === 1 ? t('subscriptions.total.one') : t('subscriptions.total.many', { n: group.rows.length });
  return (
    <details
      onToggle={(event) => setOpen(event.currentTarget.open)}
      className="group border-b border-gray-200 last:border-b-0"
      data-testid="subscriptions.provider"
      data-provider={group.provider}
    >
      <summary className={`${GRID} ${SUMMARY} py-1.5`} data-testid="subscriptions.provider.summary">
        <span className="flex min-w-0 flex-wrap items-center gap-x-2">
          <span aria-hidden="true" className={`${TRIANGLE} group-open:rotate-90`}>
            ▶
          </span>
          <span className="truncate font-semibold">{group.name}</span>
          <span className="shrink-0 text-sm text-gray-700" data-testid="subscriptions.provider.total">
            {total}
          </span>
          {/* subscriptions only to look at are never "usable": they count neither in X nor in N */}
          {group.counted > 0 && (
            <span
              className={`shrink-0 text-sm font-semibold ${group.usable === 0 ? 'text-red-800' : 'text-green-800'}`}
              data-testid="subscriptions.provider.usable"
              data-usable={group.usable}
            >
              {t('subscriptions.usable', { n: group.usable, total: group.counted })}
            </span>
          )}
          {group.viewOnly > 0 && (
            <span className="shrink-0 text-xs text-gray-700" data-testid="subscriptions.provider.view-only">
              {t('subscriptions.view-only.count', { n: group.viewOnly })}
            </span>
          )}
          {/* subscriptions that do not verify are never "usable" and in no count: named apart (ADR-082 §9.14) */}
          {group.unverifiable > 0 && (
            <span
              className="shrink-0 text-xs font-semibold text-red-800"
              data-testid="subscriptions.provider.unverifiable"
            >
              {t('subscriptions.unverifiable.count', { n: group.unverifiable })}
            </span>
          )}
          {group.asking > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid="subscriptions.provider.asking">
              {t('subscriptions.asking', { n: group.asking })}
            </span>
          )}
          {group.nextRelease !== null && (
            <span
              // the release with its date may be wider than a phone: it wraps, never scrolls the page
              className={`min-w-0 text-sm [overflow-wrap:anywhere] ${group.usable === 0 ? 'font-semibold text-red-800' : 'text-gray-700'}`}
              data-testid="subscriptions.provider.release"
            >
              {release('subscriptions.next-release', group.nextRelease, now)}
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
            <Bar
              free={group.headline.freePercent}
              label={`${group.name} – ${total}`}
              testId="subscriptions.provider.bar"
            />
            <span className={`${FREE} font-semibold`} data-testid="subscriptions.provider.free">
              {netText(group.headline.freePercent)}
            </span>
          </>
        )}
      </summary>
      {open && (
        <ul className="flex flex-col divide-y divide-gray-100 pb-2" data-testid="subscriptions.provider.details">
          {group.rows.map((row) => (
            <Account key={row.key} row={row} now={now} {...(onLogin !== undefined && { onLogin })} />
          ))}
        </ul>
      )}
    </details>
  );
}

export function ProviderList({
  groups,
  now,
  onLogin,
}: {
  readonly groups: readonly ProviderGroup[];
  readonly now: number;
  /** The page opens a login where it is; without it (the card) a login links to it (`NeedLine`). */
  readonly onLogin?: OnLogin;
}) {
  return (
    <div
      className="flex min-w-0 flex-col rounded border border-gray-200 bg-white px-2 sm:px-3"
      data-testid="subscriptions.providers"
    >
      {groups.map((group) => (
        <Provider key={group.provider} group={group} now={now} {...(onLogin !== undefined && { onLogin })} />
      ))}
    </div>
  );
}
