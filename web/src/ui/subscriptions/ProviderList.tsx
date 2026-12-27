// The totals and the single subscriptions of "My subscriptions" in three levels (rule E-30, KOR-68, ADR-091 section 3):
// the totals, each subscription with its one figure, and its windows of 5 hours and 7 days on a click. Everything shows
// what is LEFT ("free"), coloured by it.
// Every figure is the hub's (`core/subscriptions/summary.ts`, ADR-091 sections 3b-3d).
// 1. The totals (`CategoryTotals`), on the overview `/subscriptions` alone (ADR-796 section 13): ONE line
//    per category ("DFX Workspace" and "View only", by the use) – how many subscriptions ("10
//    subscriptions"), "net 30% free" with a bar – the mean of the one figure of its subscriptions (unreadable ones
//    counted apart; in "DFX Workspace" one only to look at not counted) –, "usable now: x of y" and the next release
//    (both without the ones only to look at). A category with more than one provider has a line per provider below.
//    The overview has no rows of single subscriptions, so the (i) of a total names none.
// 2. The single subscriptions, on the list `/subscriptions/all` only (ADR-796 section 13), each ONE row (`Account`, in
//    the windowed list of `SubscriptionsAllScreen.tsx`): its name, "usable" or "not usable", when it is usable again
//    (not usable) or its tightest window resets (usable) as time of day and time to it, a bar and "net x% free" (0 %
//    while it cannot be used). One only to look at (category `view`, "measure only") says so and shows what is left and
//    when it resets in place of "usable"; it is never red. One that does not verify (`unverifiable`, ADR-082 section
//    9.14) is named "not verifiable" with its code and why – never a nameless usable subscription – and is in no total
//    of the first level (counted apart as "n not verifiable"). One of another owner the user's sessions may use
//    (ADR-703, `source` `shared`) says through which organization or that it is of the operator's pool (ADR-754,
//    `sharedOrg`), is titled with its e-mail address like every own one (`title` of `texts.ts`; the address is sealed
//    for the organization's members, ADR-1892 section 6c), has "Copy ID" in its menu (no ID on the page, ADR-796 C9)
//    and offers no change; its details link to "Who used how much", the one place of the user's own use and tasks on it
//    (rule E-61).
// 3. A click on a subscription opens its details: the counted windows one by one (`factors`: 5 hours, week; a token
//    file its binding one), each with what is left, a bar and its reset as time of day and time to it, and the source
//    and age of its measurement; also its facts, each once: status, note, use, listed, plan and changed, and
//    the way to the page where it is renamed, noted, its use set, logged out and removed ("Manage subscriptions",
//    ADR-642).
// Every figure has its (i) (`Why`): how exactly it is computed, with the numbers of its line. A row opens and closes
// with a button (`aria-expanded`), so the buttons of a line – its (i), its login, its menu – are not nested in another
// control. Nothing missing is shown as 0 %.
import { type ReactNode, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import {
  asksOwner,
  freeLevel,
  loginPath,
  providerName,
  sharedOrg,
  startLoginPath,
  type SubscriptionRow,
  unverifiable,
} from '../../core/subscriptions/subscriptions';
import { measurementFailed } from '../../core/subscriptions/overview-view';
import type { Account as Figures, Entry, Factor, Section, Totals } from '../../core/subscriptions/summary';
import { Info } from '../calm/Info';
import { useI18n } from '../i18n';
import { OLD_MS, useTexts, useWhen } from './texts';
import { OrgName } from './UseEditor';
import { WhyAccount, WhyTotal, WhyWindow } from './Why';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/sublimits';

const LEVEL_CLASS = { ok: 'bg-blue-700', warn: 'bg-amber-500', low: 'bg-red-600' } as const;
// One line: texts | bar | share left. On a phone the bar takes a second row of its own below the texts, so nothing is
// squeezed and nothing overflows; from `sm` on the three sit in one row, the columns of every line aligned. The share
// left carries its (i) and is as wide as both need, so on a phone it never runs into the texts.
// The row of a subscription gives its texts the whole width of a phone, with bar and share left on one line below.
const GRID =
  'grid grid-cols-[minmax(0,1fr)_minmax(8.5rem,max-content)] items-center gap-x-2 gap-y-1 sm:grid-cols-[minmax(10rem,1fr)_minmax(4rem,14rem)_9.5rem] sm:gap-x-4';
/** The button that opens and closes a line: a full touch target, never wider than its place, so a long address wraps
 *  there instead of running under what stands beside it. */
const TOGGLE = 'flex min-h-11 min-w-11 max-w-full items-center gap-x-2 text-left';
/** The text that stands in place of bar and share. */
const NONE = 'text-sm text-gray-700 sm:col-span-2';
const FREE = 'flex items-center justify-end gap-x-1 text-right text-sm whitespace-nowrap tabular-nums';
const TRIANGLE = 'w-3 shrink-0 text-xs text-gray-600';
/** What a subscription that needs something asks for, in its sentence: a full touch target (06-web.md section 12.1). */
const ACTION = 'inline-flex min-h-11 items-center font-semibold text-blue-800 underline';

/** Opens a login of a subscription where it is shown (the full page); without it the line links to it. */
export type OnLogin = (row: SubscriptionRow) => void;

/** A row that opens and closes: its state, and the props of its button and of what it opens. */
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
}

/** The triangle of a line that opens. */
function Triangle({ open }: { readonly open: boolean }) {
  return (
    <span aria-hidden="true" className={`${TRIANGLE} ${open ? 'rotate-90' : ''}`}>
      ▶
    </span>
  );
}

/**
 * What a subscription that needs something shows instead of "not readable": what is to be done, the button
 * to it and since when – "Login needed – log in now · for 13 h" – and below why (the cause, what stops the platform).
 * The platform at work (`renewing`) has no button, and neither has one of another owner: it says that its owner has to
 * log it in or pass the check (ADR-1892 section 6f). Used by the overview's subscriptions and the home page's
 * "Needs your decision".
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
  const { t, since, needText } = useTexts();
  const need = row.need;
  if (need === null) return null;
  const action = row.status === 'check_needed' ? 'check' : 'login';
  const label = t(`subscriptions.action.${action}`);
  // a token file is replaced by the operator on the device: no login here (a record and the second agent program's
  // own login log in, `startLoginPath`)
  const asking = asksOwner(row.status) && (row.source === 'record' || row.source === 'program');
  const foreign = row.source === 'shared';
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
              <Link to={startLoginPath(row)} className={ACTION} data-testid="subscriptions.need.action">
                {label}
              </Link>
            ) : (
              <button
                type="button"
                className={ACTION}
                onClick={() => onLogin(row)}
                data-testid="subscriptions.need.action"
              >
                {label}
              </button>
            )}
          </>
        )}
        {foreign && asksOwner(row.status) && (
          <span className="text-gray-700" data-testid="subscriptions.need.owner">
            {' – '}
            {t(`subscriptions.owner.${action}`)}
          </span>
        )}
        <span className="text-gray-700" data-testid="subscriptions.need.since">
          {' · '}
          {since(need.since, now)}
        </span>
      </span>
      <span className="text-xs text-gray-700" data-testid="subscriptions.need.why">
        {needText(need, foreign)}
      </span>
    </span>
  );
}

/** A bar of the share LEFT: filled as far as something is left, coloured by it. The one bar of a share left of the
 *  three levels. */
function Bar({
  free,
  label,
  testId,
  minor = false,
  beside = false,
}: {
  readonly free: number;
  readonly label: string;
  readonly testId: string;
  /** A detail of the third level: thinner. */
  readonly minor?: boolean;
  /** Also on a phone beside the share left (a subscription's row, whose texts take the line above for themselves). */
  readonly beside?: boolean;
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
      // the design's share bar: 6 px (4 px in a detail), fully rounded on the quiet track
      className={`block ${minor ? 'h-1' : 'h-1.5'} ${beside ? '' : 'order-last col-span-2'} w-full overflow-hidden rounded-full bg-gray-100 sm:order-none sm:col-span-1`}
      data-testid={testId}
      data-level={level}
    >
      <span className={`block h-full ${LEVEL_CLASS[level]}`} style={{ width: `${shown}%` }} />
    </span>
  );
}

/**
 * Why a subscription is "not verifiable" (ADR-082 section 9.14): that it is never usable and offered to no session,
 * and what the error catalog (06-web.md section 2.5) says about its code – for `author_not_writer` the one step that
 * re-signs a record a replaced agent of the user wrote last. The status with the code stands once, in place of the
 * figure (`subscriptions.account.none`). A row without a code - the hub's verdict alone, the second agent program's
 * own login (`programRow`) - names no reason of the catalog: only that it is never usable. Nothing for any other
 * subscription.
 */
export function UnverifiableLine({ row }: { readonly row: SubscriptionRow }) {
  const { t, error } = useI18n();
  if (!unverifiable(row)) return null;
  if (row.code === null)
    return (
      <span className="flex min-w-0 flex-col" data-testid="subscriptions.unverifiable">
        <span className="text-xs text-gray-700" data-testid="subscriptions.unverifiable.why">
          {t('subscription-login.status.unverifiable')}
        </span>
      </span>
    );
  const code = row.code;
  const reason = error(code);
  return (
    <span className="flex min-w-0 flex-col" data-testid="subscriptions.unverifiable" data-code={code}>
      <span className="text-xs text-gray-700" data-testid="subscriptions.unverifiable.why">
        {t('subscription-login.status.unverifiable')}. {reason.body} {reason.action}
      </span>
    </span>
  );
}

/** Level 3: one counted window of a subscription with what is left, its reset and its (i). */
function AccountWindow({
  entry,
  account,
  factor,
  now,
}: {
  readonly entry: Entry;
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
        <WhyWindow entry={entry} factor={factor} now={now} />
      </span>
    </div>
  );
}

/** Who may use a subscription besides its owner: own sessions, the pool, organizations, or "measure only". */
function sharing({ t, locale }: Pick<ReturnType<typeof useTexts>, 't' | 'locale'>, row: SubscriptionRow): string {
  if (row.use === null) return '—';
  if (row.use === 'own') return t('subscriptions.use.own');
  const parts = [
    ...(row.use.pool ? [t('subscriptions.use.pool')] : []),
    ...(row.use.orgs.length === 1 ? [t('subscriptions.use.orgs.one')] : []),
    ...(row.use.orgs.length > 1 ? [t('subscriptions.use.orgs', { n: formatNumber(row.use.orgs.length, locale) })] : []),
  ];
  return parts.length === 0 ? t('subscriptions.use.measure') : parts.join(', ');
}

/** One fact of a subscription on its third level of the page. */
function Fact({ name, children }: { readonly name: string; readonly children: ReactNode }) {
  const { t } = useTexts();
  return (
    <>
      <dt className="text-gray-600">{t(`subscriptions.col.${name}`)}</dt>
      <dd className="min-w-0 [overflow-wrap:anywhere]" data-testid={`subscriptions.account.fact.${name}`}>
        {children}
      </dd>
    </>
  );
}

/** Through which organization the user's sessions may use a subscription of another owner, or that it is of the
 *  operator's pool (ADR-754, `sharedOrg`). */
function SharedLine({ row }: { readonly row: SubscriptionRow }) {
  const { t } = useTexts();
  const org = sharedOrg(row);
  return (
    <span className="text-gray-700" data-testid="subscriptions.account.shared" data-org={org ?? 'pool'}>
      {org === null ? (
        t('subscriptions.shared.group.pool')
      ) : (
        <>
          {t('subscriptions.shared.group.org')} <OrgName org={org} />
        </>
      )}
    </span>
  );
}

/** Level 2: one subscription – its line with its menu, and opened (level 3) its windows, its measurement and its
 *  facts. The content of one row of the windowed list. */
export function Account({
  entry,
  now,
  onLogin,
  fable,
  menu,
}: {
  readonly entry: Entry;
  readonly now: number;
  readonly onLogin: OnLogin;
  /** The switch "Fable" (its (i) names the windows the figure combines). */
  readonly fable: boolean;
  /** The row menu (`SubscriptionRows.tsx`). */
  readonly menu: ReactNode;
}) {
  const { t, locale, age, title, detail, netText, statusText, failureLine } = useTexts();
  const when = useWhen();
  const { open, button, id } = useOpen();
  const { row, account } = entry;
  const figure = account.figure;
  const windows = account.factors;
  // the reading the hub computed the figure from (a record measured by a token file of its name: the file's)
  const read = account.measuredAt;
  // the one name of a subscription, its address (`title`), and its second line: the own name or use (`detail`)
  const name = title(row);
  const more = detail(row);
  // a subscription that needs something says since when itself (`NeedLine`), never "old", and a refused reading is no
  // old one, also of a subscription that does not verify, which names no need
  const old = read !== null && now - read > OLD_MS && row.need === null && !account.unreadable;
  // one only to look at is never "usable" and never red: it shows what is left and when it resets; its category says so
  const only = account.category === 'view';
  // one that does not verify is never usable either: it says so, with why (ADR-082 section 9.14)
  const notVerifiable = unverifiable(row);
  // one whose newest measurement failed says so and why (`account.failure`), also beside its reading
  const failed = measurementFailed(entry);
  // an older hub names no failure: then the status says more than that there is no reading
  const byStatus =
    read === null &&
    windows.length === 0 &&
    account.failure === null &&
    row.need === null &&
    row.status !== 'logged_in' &&
    row.status !== 'measured';
  // what stands in place of bar and share: with a reading never "measurement failed"
  const none =
    figure !== null ? null : notVerifiable || byStatus ? 'status' : failed && read === null ? 'failed' : 'no-data';
  const toggle = (
    <button {...button} className={TOGGLE} data-testid="subscriptions.account.toggle">
      <Triangle open={open} />
      <span className="min-w-0">
        <span className="font-medium" data-testid="subscriptions.account.title">
          {name}
        </span>
        {/* the own name or use once, never the address again */}
        {more !== null && more !== name && (
          <span className="text-gray-600" data-testid="subscriptions.account.detail">
            {' '}
            {more}
          </span>
        )}
        {/* the provider of every entry (SUB-PROVIDER), the one the hub names for its figures: the list filters by it */}
        <span className="text-gray-600" data-testid="subscriptions.account.provider" data-provider={account.provider}>
          {' '}
          · {providerName(account.provider)}
        </span>
      </span>
    </button>
  );
  return (
    <div
      data-testid="subscriptions.account"
      data-key={row.key}
      data-status={row.status}
      data-usable={
        only ? 'view-only' : notVerifiable ? 'unverifiable' : figure === null ? 'unknown' : figure.usable ? 'yes' : 'no'
      }
      data-exhausted={account.state === 'exhausted' ? 'yes' : 'no'}
      data-view-only={only ? 'yes' : 'no'}
    >
      <div data-testid="subscriptions.account.details" data-open={open ? 'yes' : 'no'}>
        <div className="flex min-w-0 items-start gap-x-1">
          <div
            className={`${GRID} min-w-0 flex-1 rounded py-1 ${only ? 'bg-gray-100' : figure !== null && !figure.usable ? 'bg-red-50' : ''}`}
            data-testid="subscriptions.account.summary"
          >
            {/* on a phone the texts take the whole width: an address breaks only where it is longer than the row */}
            <span className="col-span-2 flex min-w-0 flex-col text-sm [overflow-wrap:anywhere] sm:col-span-1">
              <span className="flex min-w-0 flex-wrap items-center gap-x-1">
                {toggle}
                {/* the mark only: the age of the measurement is on the third level */}
                {old && (
                  <span className="font-semibold text-red-800" data-testid="subscriptions.account.old">
                    · {t('subscriptions.old.mark')}
                  </span>
                )}
              </span>
              <span className="flex min-w-0 flex-col pl-5">
                {row.source === 'shared' && <SharedLine row={row} />}
                {only && (
                  <span className="text-gray-700">
                    <span className="font-semibold" data-testid="subscriptions.account.view">
                      {t('subscriptions.row.view')}
                    </span>{' '}
                    {figure !== null && <span data-testid="subscriptions.account.when">{when(figure, now, true)}</span>}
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
                {failed && (
                  <span className="text-gray-700" data-testid="subscriptions.account.failure">
                    {failureLine(account.failure, now)}
                  </span>
                )}
                <NeedLine row={row} now={now} onLogin={onLogin} />
                <UnverifiableLine row={row} />
                {/* a further subscription without a token logs in again, also one that keeps its last measurement */}
                {row.status === 'not_logged_in' && row.source === 'record' && !row.primary && (
                  <button
                    type="button"
                    className="inline-flex min-h-11 items-center self-start font-semibold text-blue-800 underline"
                    onClick={() => onLogin(row)}
                    data-testid="subscriptions.account.login"
                  >
                    {t('subscriptions.login')}
                  </button>
                )}
              </span>
            </span>
            {none !== null ? (
              <span className={`${NONE} col-span-2 pl-5 sm:pl-0`} data-testid="subscriptions.account.none">
                {none === 'status'
                  ? statusText(row)
                  : t(none === 'no-data' ? 'subscriptions.no-data' : 'subscriptions.row.failed')}
              </span>
            ) : (
              <>
                <Bar free={figure!.freePercent} label={name} testId="subscriptions.account.bar" beside />
                <span className={`${FREE} font-semibold`}>
                  <span data-testid="subscriptions.account.free">{netText(figure!.freePercent)}</span>
                  <WhyAccount entry={entry} figure={figure!} fable={fable} now={now} />
                </span>
              </>
            )}
          </div>
          {/* the place of the menu stays free in a row without one, so the bars of all rows align */}
          <span className="flex min-h-11 w-11 shrink-0 items-center justify-end md:w-8">{menu}</span>
        </div>
        {open && (
          <div id={id} className="flex flex-col pb-2" data-testid="subscriptions.account.windows">
            {windows.map((factor) => (
              <AccountWindow key={factor.window} entry={entry} account={name} factor={factor} now={now} />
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
            <dl
              className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-0.5 pt-1 pl-10 text-xs"
              data-testid="subscriptions.account.facts"
            >
              {/* the status where the line does not say it already (its need, or in place of the figure) */}
              {row.need === null && none !== 'status' && <Fact name="status">{statusText(row)}</Fact>}
              <Fact name="note">{row.note ?? '—'}</Fact>
              <Fact name="use">{sharing({ t, locale }, row)}</Fact>
              <Fact name="listed">{t(`subscriptions.source.${row.source}`)}</Fact>
              <Fact name="plan">{row.state ?? '—'}</Fact>
              <Fact name="changed">{row.changedAt === null ? '—' : age(row.changedAt, now)}</Fact>
            </dl>
            {row.source === 'shared' && (
              <Link
                // the user's own use of it and tasks on it: their one place (rule E-61, ADR-642)
                to="/subscriptions/usage"
                className="ml-10 inline-flex min-h-11 items-center self-start text-xs text-blue-800 underline"
                data-testid="subscriptions.account.mine"
              >
                {t('subscriptions.mine.link')}
              </Link>
            )}
            {(row.source === 'record' || row.source === 'program') && (
              <Link
                // the own subscription and the second agent program's own login where their login lives
                // (`loginPath`), a further one on the page "Manage subscriptions" of the category (ADR-642)
                to={row.primary || row.source === 'program' ? loginPath(row) : '/subscriptions/manage'}
                className="ml-10 inline-flex min-h-11 items-center self-start text-xs text-blue-800 underline"
                data-testid="subscriptions.account.manage"
              >
                {t(row.primary || row.source === 'program' ? 'subscriptions.manage.own' : 'subscriptions.manage')}
              </Link>
            )}
            {row.source === 'record' && (
              <Link
                // when the provider or the platform refused it, and what ended that (SUB-LIMITS): its own page
                to={`/subscriptions/limits/${encodeURIComponent(row.key)}`}
                className="ml-10 inline-flex min-h-11 items-center self-start text-xs text-blue-800 underline"
                data-testid="subscriptions.account.limits"
              >
                {t('sublimits.link')}
              </Link>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

/** What every total of a page shares. */
interface TotalsView {
  /** The subscriptions of the page with the hub's figures by key. */
  readonly found: ReadonlyMap<string, Figures>;
  readonly now: number;
  /** The switch "Fable" of the variant the totals come from (their (i) names the windows every figure combines). */
  readonly fable: boolean;
  /** Whether the totals are of the newest read. After a failed one the figures stay, but none asks for an action: the
   *  subscription may be logged in by now. */
  readonly current: boolean;
}

/**
 * Level 1: one total – a provider (`subscriptions.provider`) or a category of the page (`subscriptions.section`, its
 * name a heading). `only`: the total of the subscriptions only to look at (no "usable now", no next release).
 */
function TotalLine({
  prefix,
  title,
  label,
  heading,
  info,
  totals,
  view,
  only,
  attributes,
}: {
  readonly prefix: 'subscriptions.provider' | 'subscriptions.section';
  /** The name of the total. */
  readonly title: ReactNode;
  /** The name of the total as text (its bar, its (i)). */
  readonly label: string;
  readonly heading: boolean;
  /** The (i) beside the name: what the total holds. */
  readonly info?: ReactNode;
  readonly totals: Totals;
  readonly view: TotalsView;
  readonly only: boolean;
  readonly attributes: Readonly<Record<`data-${string}`, string>>;
}) {
  const { t, locale, age, release, netText } = useTexts();
  const { now } = view;
  const count = (value: number) => formatNumber(value, locale);
  // without a figure: nothing it holds has a reading and some measurement failed (the hub's `failed`), else no data
  const failed =
    totals.parts.some((part) => part.left === 'failed') &&
    totals.parts.every((part) => (view.found.get(part.key)?.measuredAt ?? null) === null);
  // how many of them ask their owner to act (a login or a check for humans), and below how many it holds: the hub's
  // numbers (SUB-OVERVIEW-COUNTS), none named while an older hub sends none or the newest read failed (`current`)
  const asking = view.current ? (totals.asking ?? 0) : 0;
  const headlineAt = totals.headline?.measuredAt ?? null;
  // the line stands for every subscription it holds, never for one of them (one may carry its name)
  const total =
    totals.total === null
      ? null
      : totals.total === 1
        ? t('subscriptions.total.one')
        : t('subscriptions.total.many', { n: count(totals.total) });
  return (
    <div className="border-b border-gray-200 last:border-b-0" data-testid={prefix} {...attributes}>
      <div className={`${GRID} py-2`} data-testid={`${prefix}.summary`}>
        <span className="flex min-w-0 flex-wrap items-center gap-x-2">
          {heading ? (
            <span className="flex min-w-0 items-center">
              <h2 className="text-base font-semibold [overflow-wrap:anywhere]">{title}</h2>
              {info}
            </span>
          ) : (
            <span className="font-semibold [overflow-wrap:anywhere]">{title}</span>
          )}
          {total !== null && (
            <span className="shrink-0 text-sm text-gray-700" data-testid={`${prefix}.total`}>
              {total}
            </span>
          )}
          {/* subscriptions only to look at are never "usable": they count neither in X nor in N */}
          {totals.counted > 0 && (
            <span
              className={`min-w-0 text-sm font-semibold ${totals.usable === 0 ? 'text-red-800' : 'text-green-800'}`}
              data-testid={`${prefix}.usable`}
              data-usable={totals.usable}
            >
              {t('subscriptions.usable', { n: count(totals.usable), total: count(totals.counted) })}
            </span>
          )}
          {/* subscriptions that do not verify are never "usable" and in no count: named apart (ADR-082 §9.14) */}
          {totals.unverifiable > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.unverifiable`}>
              {t('subscriptions.unverifiable.count', { n: count(totals.unverifiable) })}
            </span>
          )}
          {asking > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.asking`}>
              {t('subscriptions.asking', { n: count(asking) })}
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
          {headlineAt !== null && now - headlineAt > OLD_MS && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.old`}>
              {t('subscriptions.old', { age: age(headlineAt, now) })}
            </span>
          )}
        </span>
        {totals.headline === null ? (
          <span className={NONE} data-testid={`${prefix}.none`}>
            {t(failed ? 'subscriptions.row.failed' : 'subscriptions.no-data')}
          </span>
        ) : (
          <>
            <Bar
              free={totals.headline.freePercent}
              label={total === null ? label : `${label} – ${total}`}
              testId={`${prefix}.bar`}
            />
            <span className={`${FREE} font-semibold`}>
              <span data-testid={`${prefix}.free`}>{netText(totals.headline.freePercent)}</span>
              <WhyTotal
                name={label}
                totals={totals}
                found={view.found}
                headline={totals.headline}
                view={only}
                fable={view.fable}
                testId={`${prefix}.why`}
              />
            </span>
          </>
        )}
      </div>
    </div>
  );
}

/** One category of the page with its own total; one provider is named in its line, several each get their own line
 *  below. */
function CategoryBlock({ section, view }: { readonly section: Section; readonly view: TotalsView }) {
  const { t } = useTexts();
  const only = section.category === 'view';
  const name = t(`subscriptions.section.${section.category}`);
  const single = section.groups.length === 1 ? section.groups[0]! : null;
  return (
    <section
      className="flex min-w-0 flex-col rounded border border-gray-200 bg-white px-2 sm:px-4"
      aria-label={name}
      data-testid="subscriptions.category"
      data-category={section.category}
    >
      <TotalLine
        prefix="subscriptions.section"
        title={
          <>
            {name}
            {single !== null && <span className="font-normal text-gray-700"> · {providerName(single.provider)}</span>}
          </>
        }
        label={name}
        heading
        info={
          <Info topic={name} testId="subscriptions.section.info">
            {t(only ? 'subscriptions.section.view.hint' : 'subscriptions.section.workspace.hint')}
          </Info>
        }
        totals={section}
        view={view}
        only={only}
        attributes={{ 'data-category': section.category }}
      />
      {single === null && (
        <div className="flex flex-col pl-4" data-testid="subscriptions.section.providers">
          {section.groups.map((group) => (
            <TotalLine
              key={group.provider}
              prefix="subscriptions.provider"
              title={providerName(group.provider)}
              label={providerName(group.provider)}
              heading={false}
              totals={group}
              view={view}
              only={only}
              attributes={{ 'data-provider': group.provider }}
            />
          ))}
        </div>
      )}
    </section>
  );
}

/** The categories of the hub's summary (`sections`), "DFX Workspace" first, each with its own total and the totals of
 *  its providers; the single subscriptions are the list's (`/subscriptions/all`). */
export function CategoryTotals({ sections, ...view }: TotalsView & { readonly sections: readonly Section[] }) {
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="subscriptions.sections">
      {sections.map((section) => (
        <CategoryBlock key={section.category} section={section} view={view} />
      ))}
    </div>
  );
}
