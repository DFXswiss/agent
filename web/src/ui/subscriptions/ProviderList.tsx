// The subscriptions of "My subscriptions" in three levels (rule E-30, KOR-68, ADR-091 section 3; 2026-11-30: "ganz oben
// total nutzbar, zum beispiel 10 Abos, netto 30% noch frei / dann klick ich drauf und ich sehe die info pro abo / dann
// klick ich drauf und ich sehe die details mit 5h und 7d aufschlüsselung"). Everything shows what is LEFT ("free"),
// coloured by it.
// 1. A total ONE line: on the card per provider, on the page per category (`SectionList`, 2026-12-02: "DFX Workspace"
//    and "View only", by the use) – how many subscriptions ("10 subscriptions"), "net 30% free" with a bar – the mean of
//    the one figure of its subscriptions (`providerGroups`, `sections`, `accountFree`: per subscription the product of
//    its counted windows; unreadable ones counted apart; on the card and in "DFX Workspace" one only to look at not
//    counted) –, "usable now: x of y" and the next release (both without the ones only to look at, which the card counts
//    apart as "n view only"). A category with more than one provider lists a line per provider inside.
// 2. A click opens the list of its subscriptions: per subscription ONE line – its name, "usable" or "not usable", when
//    it is usable again (not usable) or its tightest window resets (usable) as time of day and time to it, a bar and
//    "net x% free" (0 % while it cannot be used). One only to look at ("measure only", `viewOnly`) carries the mark
//    "view only" on the card in place of "usable", with what is left and when it resets; it is never red. One that does
//    not verify (`unverifiable`, ADR-082 section 9.14) is named "not verifiable" with its code and why – never a nameless
//    usable subscription – and is in no total of the first level (counted apart as "n not verifiable").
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
  type Section,
  type SubscriptionRow,
  type Totals,
  unverifiable,
  viewOnly,
} from '../../core/subscriptions/subscriptions';
import { useI18n } from '../i18n';
import { OLD_MS, useTexts, useWhen } from './texts';
import { WhyAccount, WhyTotal, WhyWindow } from './Why';
import '../../core/i18n/lazy/subscription-login';

const LEVEL_CLASS = { ok: 'bg-green-600', warn: 'bg-amber-500', low: 'bg-red-600' } as const;
// One line: texts | bar | share left. On a phone the bar takes a second row of its own below the texts, so nothing is
// squeezed and nothing overflows; from `sm` on the three sit in one row, the columns of every line aligned. The share
// left carries its (i).
const GRID =
  'grid grid-cols-[minmax(0,1fr)_8.5rem] items-center gap-x-2 gap-y-1 sm:grid-cols-[minmax(10rem,1fr)_minmax(4rem,14rem)_9.5rem] sm:gap-x-3';
/** The button that opens and closes a line: a full touch target. */
const TOGGLE = 'flex min-h-11 min-w-11 items-center gap-x-2 text-left';
/** The text that stands in place of bar and share. */
const NONE = 'text-sm text-gray-700 sm:col-span-2';
const FREE = 'flex items-center justify-end gap-x-1 text-right text-sm whitespace-nowrap tabular-nums';
const TRIANGLE = 'w-3 shrink-0 text-xs text-gray-600';
/** What a subscription that needs something asks for, in its sentence: a full touch target (06-web.md section 12.1). */
const ACTION = 'inline-flex min-h-11 items-center font-semibold text-blue-800 underline';

/** Opens a login of a subscription where it is shown (the full page); without it the line links to it. */
export type OnLogin = (row: SubscriptionRow) => void;

/** A line that opens and closes: its state, and the props of its button and of what it opens. */
function useOpen() {
  const [open, setOpen] = useState(false);
  const id = useId();
  return {
    open,
    button: {
      type: 'button' as const,
      'aria-expanded': open,
      // only while what it opens is there (axe aria-valid-attr-value)
      ...(open && { 'aria-controls': id }),
      onClick: () => setOpen((value) => !value),
    },
    id,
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
    row.name ?? (row.primary ? t('subscriptions.own') : (row.email ?? t('subscriptions.unnamed')));
  /** A share left as text: "82% free". */
  const freeText = (free: number): string => t('subscriptions.free', { p: percent(free) });
  /** The one figure as text: "net 30% free". */
  const netText = (free: number): string => t('subscriptions.net', { p: percent(free) });
  /** How long something has lasted: "for 13 h". */
  const since = (at: number, now: number): string => {
    const parts = ageParts(at, now);
    return t(`subscriptions.since.${parts.unit}`, { n: parts.value });
  };
  const needAction = (status: SubscriptionRow['status']): string => {
    switch (status) {
      case 'check_needed':
        return t('subscriptions.action.check');
      default:
        return t('subscriptions.action.login');
    }
  };
  return { t, locale, until, release, age, windowName, rowName, freeText, netText, since, needAction };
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
  const { t, since, needAction } = useTexts();
  const need = row.need;
  if (need === null) return null;
  const label = needAction(row.status);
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

/** Level 3: one counted window of a subscription with what is left, its reset and its (i). */
function AccountWindow({
  row,
  account,
  factor,
  now,
}: {
  readonly row: SubscriptionRow;
  readonly account: string;
  readonly factor: Factor;
  readonly now: number;
}) {
  const { t, release, windowName, freeText } = useTexts();
  const name = windowName(factor.window);
  return (
    // as high as the touch target of its (i): the (i) of two windows never overlap (06-web.md section 12.1)
    <div
      className={`${GRID} min-h-11 py-0.5 text-sm`}
      data-testid="subscriptions.account.window"
      data-window={factor.window}
    >
      <span className="flex min-w-0 flex-col pl-10">
        <span>{name}</span>
        <span className="text-xs text-gray-600" data-testid="subscriptions.account.reset">
          {factor.resetsAt === null
            ? ''
            : factor.reset
              ? t('subscriptions.until.due')
              : release('subscriptions.resets', factor.resetsAt, now)}
        </span>
      </span>
      <Bar free={factor.free} label={`${account} – ${name}`} testId="subscriptions.account.window.bar" minor />
      <span className={FREE}>
        <span data-testid="subscriptions.account.window.free">{freeText(factor.free)}</span>
        <WhyWindow row={row} factor={factor} now={now} />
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
  const { open, button, id } = useOpen();
  const figure = accountFree(row, now);
  const windows = factors(row.reading?.windows ?? [], now);
  const read = row.reading?.fetchedAt ?? null;
  const name = rowName(row);
  // a subscription that needs something says since when itself (`NeedLine`), never "old"
  const old = read !== null && now - read > OLD_MS && row.need === null;
  // one only to look at is never "usable" and never red: it shows what is left and when it resets
  const only = viewOnly(row);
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
      <div data-testid="subscriptions.account.details" data-open={open ? 'yes' : 'no'}>
        <div
          className={`${GRID} rounded py-1 ${only ? 'bg-gray-100' : figure !== null && !figure.usable ? 'bg-red-50' : ''}`}
          data-testid="subscriptions.account.summary"
        >
          <span className="flex min-w-0 flex-col pl-5 text-sm [overflow-wrap:anywhere]">
            <span className="flex min-w-0 flex-wrap items-center gap-x-1">
              <button {...button} className={TOGGLE} data-testid="subscriptions.account.toggle">
                <Triangle open={open} />
                <span className="min-w-0">
                  <span className="font-medium">{name}</span>
                  {/* the address once: an unnamed subscription is named by it already */}
                  {row.email !== null && row.email !== name && <span className="text-gray-600"> {row.email}</span>}
                </span>
              </button>
              {only && !full && <ViewOnlyMark testId="subscriptions.account.view-only" />}
              {/* the mark only: the age of the measurement is on the third level */}
              {old && (
                <span className="font-semibold text-red-800" data-testid="subscriptions.account.old">
                  · {t('subscriptions.old.mark')}
                </span>
              )}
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
                {old ? (
                  <span className="font-semibold text-red-800" data-testid="subscriptions.account.old">
                    {' '}
                    · {t('subscriptions.old', { age: age(read, now) })}
                  </span>
                ) : null}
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
            </span>
          </span>
          {none !== null ? (
            <span className={NONE} data-testid="subscriptions.account.none">
              {windows.length > 0 || row.need !== null
                ? t('subscriptions.no-data')
                : row.status === 'logged_in' || row.status === 'measured'
                  ? t('subscriptions.not-measured')
                  : t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })}
            </span>
          ) : (
            <>
              <Bar free={figure!.freePercent} label={name} testId="subscriptions.account.bar" />
              <span className={`${FREE} font-semibold`}>
                <span data-testid="subscriptions.account.free">{netText(figure!.freePercent)}</span>
                <WhyAccount row={row} figure={figure!} fable={fable} now={now} />
              </span>
            </>
          )}
        </summary>
        {open ? (
          <div className="flex flex-col pb-2" data-testid="subscriptions.account.windows">
            {windows.map((window) => (
              <AccountWindow key={window.window} account={name} window={window} now={now} />
            ))}
            {read !== null ? (
              <span
                className={`pt-1 pl-10 text-xs ${old ? 'font-semibold text-red-800' : 'text-gray-600'}`}
                data-testid="subscriptions.account.age"
                data-old={old ? 'yes' : 'no'}
              >
                {t('subscriptions.recorded', { age: age(read, now) })}
                {row.source === 'operator' ? ` · ${t('subscriptions.by.file')}` : ` · ${t('subscriptions.by.device')}`}
              </span>
            ) : null}
          </div>
        ) : null}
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
  const { open, button, id } = useOpen();
  const measured = totals.rows.some((row) => row.reading !== null);
  // the line stands for every subscription it holds, never for one of them (one may carry its name)
  const total =
    totals.rows.length === 1 ? t('subscriptions.total.one') : t('subscriptions.total.many', { n: totals.rows.length });
  const toggle = (
    <button {...button} className={TOGGLE} data-testid={`${prefix}.toggle`}>
      <Triangle open={open} />
      <span className="font-semibold [overflow-wrap:anywhere]">{title}</span>
    </button>
  );
  return (
    <div
      className="border-b border-gray-200 last:border-b-0"
      data-testid={prefix}
      data-open={open ? 'yes' : 'no'}
      {...attributes}
    >
      <div className={`${GRID} py-1.5`} data-testid={`${prefix}.summary`}>
        <span className="flex min-w-0 flex-wrap items-center gap-x-2">
          {heading ? <h2 className="text-base">{toggle}</h2> : toggle}
          <span className="shrink-0 text-sm text-gray-700" data-testid={`${prefix}.total`}>
            {total}
          </span>
          {/* subscriptions only to look at are never "usable": they count neither in X nor in N */}
          {totals.counted > 0 && (
            <span
              className={`shrink-0 text-sm font-semibold ${totals.usable === 0 ? 'text-red-800' : 'text-green-800'}`}
              data-testid={`${prefix}.usable`}
              data-usable={totals.usable}
            >
              {t('subscriptions.usable', { n: totals.usable, total: totals.counted })}
            </span>
          )}
          {/* the page names them by their category instead */}
          {totals.viewOnly > 0 && !full && (
            <span className="shrink-0 text-xs text-gray-700" data-testid={`${prefix}.view-only`}>
              {t('subscriptions.view-only.count', { n: totals.viewOnly })}
            </span>
          )}
          {group.asking > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid="subscriptions.provider.asking">
              {t('subscriptions.asking', { n: group.asking })}
            </span>
          )}
          {totals.nextRelease !== null && (
            <span
              // the release with its date may be wider than a phone: it wraps, never scrolls the page
              className={`min-w-0 text-sm [overflow-wrap:anywhere] ${totals.usable === 0 ? 'font-semibold text-red-800' : 'text-gray-700'}`}
              data-testid={`${prefix}.release`}
            >
              {release('subscriptions.next-release', totals.nextRelease, now)}
            </span>
          )}
          {totals.headlineAt !== null && now - totals.headlineAt > OLD_MS && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.old`}>
              {t('subscriptions.old', { age: age(totals.headlineAt, now) })}
            </span>
          )}
        </span>
        {totals.headline === null ? (
          <span className={NONE} data-testid={`${prefix}.none`}>
            {t(measured ? 'subscriptions.no-data' : 'subscriptions.not-measured')}
          </span>
        ) : (
          <>
            <Bar free={totals.headline.freePercent} label={`${label} – ${total}`} testId={`${prefix}.bar`} />
            <span className={`${FREE} font-semibold`}>
              <span data-testid={`${prefix}.free`}>{netText(totals.headline.freePercent)}</span>
              <WhyTotal
                name={label}
                rows={totals.rows}
                free={totals.headline.freePercent}
                view={view}
                fable={fable}
                now={now}
                testId={`${prefix}.why`}
              />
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
    <TotalLine
      prefix="subscriptions.provider"
      title={group.name}
      label={group.name}
      heading={false}
      totals={group}
      view={view}
      fable={fable}
      full={full}
      now={now}
      attributes={{ 'data-provider': group.provider }}
    >
      {(id) => (
        <Accounts
          rows={group.rows}
          now={now}
          full={full}
          fable={fable}
          id={id}
          testId="subscriptions.provider.details"
          {...(onLogin !== undefined && { onLogin })}
        />
      )}
    </TotalLine>
  );
}

/** The card of the home page: a line per provider; a login links to the page (`NeedLine`). */
export function ProviderList({ groups, now }: { readonly groups: readonly ProviderGroup[]; readonly now: number }) {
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
