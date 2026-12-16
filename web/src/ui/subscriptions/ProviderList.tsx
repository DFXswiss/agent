// The subscriptions of "My subscriptions" in three levels (rule E-30, KOR-68, ADR-091 section 3; 2026-11-30: "ganz oben
// total nutzbar, zum beispiel 10 Abos, netto 30% noch frei / dann klick ich drauf und ich sehe die info pro abo / dann
// klick ich drauf und ich sehe die details mit 5h und 7d aufschlüsselung"). Everything shows what is LEFT ("free"),
// coloured by it.
// Every figure is the hub's (`core/subscriptions/summary.ts`, ADR-091 sections 3b-3d as of 2026-12-04): this view joins
// it with what the browser knows of each subscription (`Entry`: name, status, use, …) by its key and shows it as it is.
// 1. A total ONE line per category (`SectionList`, 2026-12-02: "DFX Workspace" and "View only", by the use) – how many
//    subscriptions ("10 subscriptions"), "net 30% free" with a bar – the mean of the one figure of its subscriptions
//    (unreadable ones counted apart; in "DFX Workspace" one only to look at not counted) –, "usable now: x of y" and
//    the next release (both without the ones only to look at). A category with more than one provider lists a line
//    per provider inside.
// 2. A click opens the list of its subscriptions, in the order of "Sort by" (`sorted`): per subscription ONE line –
//    its name, "usable" or "not usable", when it is usable again (not usable) or its tightest window resets (usable) as
//    time of day and time to it, a bar and "net x% free" (0 % while it cannot be used). One only to look at (category
//    `view`, "measure only") shows what is left and when it resets in place of "usable"; it is never red. One that does
//    not verify (`unverifiable`, ADR-082 section 9.14) is named "not verifiable" with its code and why – never a
//    nameless usable subscription – and is in no total of the first level (counted apart as "n not verifiable").
//    The subscriptions of other owners the user's sessions may use (ADR-703, `source` `shared`) follow the own ones
//    apart, under "Used by your tasks, owned by others", every one (never cut, ADR-788 section 2 l), grouped by the
//    organization they are usable through and the operator's pool last (ADR-754, `sharedGroups`), each group a
//    windowed list (`WindowedList`, ADR-086 section 1): one shared with an organization is "Subscription of <owner>" with
//    the owner's member name of that organization, one of the pool "Shared subscription", each with the copy control
//    of its ID beside the name (`NameWithId`: no ID on the page, ADR-796 C9); they offer
//    no change (no login, no link to "Manage subscriptions"); their third level links to "Who used how much", the one
//    place of the user's own use and tasks on them (rule E-61).
// 3. A click on a subscription opens its details: the counted windows one by one (`factors`: 5 hours, week; a token
//    file its binding one), each with what is left, a bar and its reset as time of day and time to it, and the source
//    and age of its measurement; also what the table showed before it was removed (2026-12-02: every piece of
//    information once): status, note, use, listed, plan and changed, and the way to the page where it is renamed,
//    noted, its use set, logged out and removed ("Manage subscriptions", ADR-642).
// Every figure has its (i) (`Why`): how exactly it is computed, with the numbers of its line. The lines open and close
// with a button (`aria-expanded`), so the buttons of a line – its (i), its login – are not nested in another control.
// Nothing missing is shown as 0 %. Used by the full list `/subscriptions/all` only (`SectionList`; rule E-61, ADR-642:
// the card of the home page that repeated it is a link now). The search of that page (`Shown.query`) narrows the lines
// of level 2 by the name they show and holds the levels open; no total and no (i) changes with it.
import { type ReactNode, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  asksOwner,
  freeLevel,
  loginPath,
  ownerAsks,
  providerName,
  sharedGroups,
  sharedOrg,
  startLoginPath,
  type SubscriptionRow,
  unverifiable,
} from '../../core/subscriptions/subscriptions';
import { orgEntry } from '../../core/store/slices/orgs';
import { PROFILE_KINDS, selectDirectory } from '../../core/tasks/directory';
import { pullOnce } from '../../core/tasks/pull';
import { useStore } from '../hooks/useStore';
import {
  type Entry,
  type Factor,
  type Group,
  type Ordering,
  type Section,
  sorted,
  type Totals,
} from '../../core/subscriptions/summary';
import { searchMatches } from '../../core/calm/query';
import { NameWithId } from '../calm/NameWithId';
import { useI18n } from '../i18n';
import { type RowProps, WindowedList } from '../lists/WindowedList';
import { personName } from '../names/names';
import { useAppEnv } from '../shell/context';
import { OLD_MS, OwnerNames, useTexts, useWhen } from './texts';
import { OrgName } from './UseEditor';
import { WhyAccount, WhyTotal, WhyWindow } from './Why';
import '../../core/i18n/lazy/subscription-login';
import '../../core/i18n/lazy/sublimits';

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

/** A line that opens and closes: its state, and the props of its button and of what it opens. `query`: the search
 *  text of the page – a search holds the line open, so what it finds is seen without a click on every level; its
 *  button still closes it, for that search text only: another text is another search and opens it again. */
function useOpen(query = '') {
  const held = query !== '';
  const [chosen, setChosen] = useState(false);
  // the search text during which the line was closed by hand
  const [shutFor, setShutFor] = useState<string | null>(null);
  const shut = shutFor === query;
  const setShut = (toggle: (value: boolean) => boolean) => setShutFor(toggle(shut) ? query : null);
  const open = held ? !shut : chosen;
  const id = useId();
  return {
    open,
    button: {
      type: 'button' as const,
      'aria-expanded': open,
      // only while what it opens is there (axe aria-valid-attr-value)
      ...(open && { 'aria-controls': id }),
      onClick: () => (held ? setShut((value) => !value) : setChosen((value) => !value)),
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
 * What a subscription that needs something shows instead of "not readable" (2026-12-01): what is to be done, the button
 * to it and since when – "Login needed – log in now · for 13 h" – and below why (the cause, what stops the platform).
 * The platform at work (`renewing`) has no button. Used by the overview's subscriptions and the home page's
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
  const { t, since } = useTexts();
  const need = row.need;
  if (need === null) return null;
  const action = row.status === 'check_needed' ? 'check' : 'login';
  const label = t(`subscriptions.action.${action}`);
  // a token file is replaced by the operator on the device: no login here (a record and the second agent program's
  // own login log in, `startLoginPath`)
  const asking = asksOwner(row.status) && (row.source === 'record' || row.source === 'program');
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

/** A bar of the share LEFT: filled as far as something is left, coloured by it. The one bar of a share left of the
 *  area: the three levels and the rows of the landing page (`SubscriptionRows.tsx`) draw it. */
export function Bar({
  free,
  label,
  testId,
  minor = false,
  inline = false,
}: {
  readonly free: number;
  readonly label: string;
  readonly testId: string;
  /** A detail of the third level: thinner. */
  readonly minor?: boolean;
  /** Beside its number in a line of the caller's own (a row of the landing page): it takes the room that is left,
   *  instead of its cell of the grid of the three levels. */
  readonly inline?: boolean;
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
      className={`block ${minor ? 'h-1.5' : 'h-2.5'} overflow-hidden rounded bg-gray-200 ${
        inline ? 'min-w-12 flex-1' : 'order-last col-span-2 w-full sm:order-none sm:col-span-1'
      }`}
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
function sharing(t: ReturnType<typeof useTexts>['t'], row: SubscriptionRow): string {
  if (row.use === null) return '—';
  if (row.use === 'own') return t('subscriptions.use.own');
  const parts = [
    ...(row.use.pool ? [t('subscriptions.use.pool')] : []),
    ...(row.use.orgs.length === 1 ? [t('subscriptions.use.orgs.one')] : []),
    ...(row.use.orgs.length > 1 ? [t('subscriptions.use.orgs', { n: row.use.orgs.length })] : []),
  ];
  return parts.length === 0 ? t('subscriptions.use.measure') : parts.join(', ');
}

/** One fact of a subscription on its third level of the page (what the table showed before, 2026-12-02). */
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

/** Level 2: one subscription – its line, and opened (level 3) its windows, its measurement and (page) its facts. */
function Account({
  entry,
  now,
  onLogin,
  fable,
  as: Root = 'li',
}: {
  readonly entry: Entry;
  readonly now: number;
  readonly onLogin: OnLogin;
  /** The switch "Fable" (its (i) names the windows the figure combines). */
  readonly fable: boolean;
  /** `li` in a plain list; `div` inside the `<li>` of a windowed list (`SharedRow`). */
  readonly as?: 'li' | 'div';
}) {
  const { t, age, rowName, rowTitle, emailText, sharedText, netText, statusText } = useTexts();
  const when = useWhen();
  const { open, button, id } = useOpen();
  const { row, account } = entry;
  const figure = account.figure;
  const windows = account.factors;
  // the reading the hub computed the figure from (a record measured by a token file of its name: the file's)
  const read = account.measuredAt;
  // the accessible name of its bars (with the ID of another owner's subscription) and the name its line shows
  const name = rowName(row);
  const shownName = rowTitle(row);
  // the address of its account, or "e-mail unknown" for an own record that names none
  const email = emailText(row);
  // a subscription that needs something says since when itself (`NeedLine`), never "old"
  const old = read !== null && now - read > OLD_MS && row.need === null;
  // one only to look at is never "usable" and never red: it shows what is left and when it resets; its category says so
  const only = account.category === 'view';
  // one that does not verify is never usable either: it says so, with why (ADR-082 section 9.14)
  const notVerifiable = unverifiable(row);
  // what stands in place of bar and share: the status itself only when there is nothing else to say
  const none =
    figure !== null
      ? null
      : !notVerifiable && (windows.length > 0 || row.need !== null)
        ? 'no-data'
        : row.status === 'logged_in' || row.status === 'measured'
          ? 'not-measured'
          : 'status';
  const toggle = (
    <button {...button} className={TOGGLE} data-testid="subscriptions.account.toggle">
      <Triangle open={open} />
      <span className="min-w-0">
        <span className="font-medium">{shownName}</span>
        {/* the address once: an unnamed subscription is named by it already */}
        {email !== null && email !== name && (
          <span
            className="text-gray-600"
            data-testid="subscriptions.account.email"
            data-known={row.email !== null ? 'yes' : 'no'}
          >
            {' '}
            {email}
          </span>
        )}
      </span>
    </button>
  );
  return (
    <Root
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
        <div
          className={`${GRID} rounded py-1 ${only ? 'bg-gray-100' : figure !== null && !figure.usable ? 'bg-red-50' : ''}`}
          data-testid="subscriptions.account.summary"
        >
          <span className="flex min-w-0 flex-col pl-5 text-sm [overflow-wrap:anywhere]">
            <span className="flex min-w-0 flex-wrap items-center gap-x-1">
              {/* another owner's subscription: its owner or a sentence (ADR-073, ADR-703, ADR-754); its ID, which
                  tells several of them apart, is not on the page but behind the copy control (ADR-796, C9) */}
              {row.source === 'shared' ? (
                <NameWithId name={sharedText(row)} id={row.key} testId="subscriptions.account.shared">
                  {toggle}
                </NameWithId>
              ) : (
                toggle
              )}
              {/* the mark only: the age of the measurement is on the third level */}
              {old && (
                <span className="font-semibold text-red-800" data-testid="subscriptions.account.old">
                  · {t('subscriptions.old.mark')}
                </span>
              )}
            </span>
            <span className="flex min-w-0 flex-col pl-5">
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
            <span className={NONE} data-testid="subscriptions.account.none">
              {none === 'status' ? statusText(row) : t(`subscriptions.${none}`)}
            </span>
          ) : (
            <>
              <Bar free={figure!.freePercent} label={name} testId="subscriptions.account.bar" />
              <span className={`${FREE} font-semibold`}>
                <span data-testid="subscriptions.account.free">{netText(figure!.freePercent)}</span>
                <WhyAccount entry={entry} figure={figure!} fable={fable} now={now} />
              </span>
            </>
          )}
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
              className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-0.5 pt-1 pl-10 text-xs"
              data-testid="subscriptions.account.facts"
            >
              {/* the status where the line does not say it already (its need, or in place of the figure) */}
              {row.need === null && none !== 'status' && <Fact name="status">{statusText(row)}</Fact>}
              <Fact name="note">{row.note ?? '—'}</Fact>
              <Fact name="use">{sharing(t, row)}</Fact>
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
    </Root>
  );
}

/** What a list of subscriptions shows: every subscription of the summary joined with its row (`entries`), and the order
 *  of "Sort by". */
export interface Shown extends Ordering {
  readonly entries: ReadonlyMap<string, Entry>;
  /** The search of the page over the names of the subscriptions ('': none). It narrows the lines of the
   *  second level only: the totals of the first level and every (i) stay the hub's figures of all their
   *  subscriptions, and the levels that hold the lines stand open while it is set. */
  readonly query: string;
  /** The hub's keys of the subscriptions that ask their owner to act (`Summary.asking`, its `owner_requests`; null from
   *  an older hub): the number "action needed" of every line of a total counts its subscriptions among them
   *  (`ownerAsks`), as the figure "Action needed" of the landing page does. */
  readonly asking: readonly string[] | null;
}

/** The entries of `keys` in the order of "Sort by" (`sorted`), narrowed by the search of the page (`Shown.query`): by
 *  the name the line shows and by its address. The full list's three levels and its list of the waiting ones
 *  (`WaitingBody` of `SubscriptionsScreen.tsx`) search and order alike. */
export function shownEntries(
  shown: Shown,
  keys: readonly string[],
  rowTitle: (row: SubscriptionRow) => string,
  locale: Parameters<typeof searchMatches>[2],
): Entry[] {
  const { query } = shown;
  return sorted(shown.entries, keys, shown.order, shown.orders).filter(
    (entry) => query === '' || searchMatches(`${rowTitle(entry.row)} ${entry.row.email ?? ''}`, query, locale),
  );
}

/** The subscriptions of a total (level 2), in the order of "Sort by": the user's own first, then apart those of
 *  other owners the user's sessions may use (ADR-703, "Used by your tasks, owned by others") – the hub counts them in
 *  the same total. */
function Accounts({
  totals,
  shown,
  now,
  onLogin,
  fable,
  id,
  testId,
}: {
  readonly totals: Totals;
  readonly shown: Shown;
  readonly now: number;
  readonly onLogin: OnLogin;
  readonly fable: boolean;
  readonly id: string;
  readonly testId: string;
}) {
  const { t, locale, rowTitle } = useTexts();
  const label = useId();
  const keys = totals.parts.map((part) => part.key);
  const { query } = shown;
  // the search of the page: by the name the line shows and by its address
  const found = shownEntries(shown, keys, rowTitle, locale);
  const items = (entries: readonly Entry[]) =>
    entries.map((entry) => <Account key={entry.row.key} entry={entry} now={now} fable={fable} onLogin={onLogin} />);
  const own = found.filter((entry) => entry.row.source !== 'shared');
  const shared = found.filter((entry) => entry.row.source === 'shared');
  const byKey = new Map(shared.map((entry) => [entry.row.key, entry]));
  if (found.length === 0 && query !== '')
    return (
      <p id={id} className="pb-2 pl-5 text-sm text-gray-600" data-testid="subscriptions.accounts.none">
        {t('calm.list.none')}
      </p>
    );
  if (shared.length === 0)
    return (
      <ul id={id} className="flex flex-col divide-y divide-gray-100 pb-2" data-testid={testId}>
        {items(own)}
      </ul>
    );
  return (
    <div id={id} className="flex flex-col pb-2" data-testid={testId}>
      {own.length > 0 && <ul className="flex flex-col divide-y divide-gray-100">{items(own)}</ul>}
      <div className="border-t border-gray-200 pt-1" data-testid="subscriptions.shared">
        <span id={label} className="block text-sm font-semibold" data-testid="subscriptions.shared.title">
          {t('subscriptions.shared.title')}
        </span>
        <span className="block text-xs text-gray-600">{t('subscriptions.shared.hint')}</span>
        {/* every one the user's sessions may use, never cut (ADR-788 section 2 l), by the organization they are usable
            through, the operator's pool last; each once (ADR-754) */}
        {sharedGroups(shared.map((entry) => entry.row)).map((group) => {
          const entries = group.rows.map((row) => ({ entry: byKey.get(row.key)!, now, fable, onLogin }));
          return group.org === null ? (
            <SharedGroup key="pool" title={t('subscriptions.shared.group.pool')} items={entries} />
          ) : (
            <SharedGroup
              key={group.org}
              title={
                <>
                  {t('subscriptions.shared.group.org')} <OrgName org={group.org} />
                </>
              }
              items={entries}
              org={group.org}
            />
          );
        })}
      </div>
    </div>
  );
}

/** One row of a list of subscriptions of other owners (`SharedGroup`): the subscription with what its line needs. */
interface SharedItem {
  readonly entry: Entry;
  readonly now: number;
  readonly fable: boolean;
  readonly onLogin: OnLogin;
}

/** Rows added by a move (twice that at first), and the most ever rendered, of a list of shared subscriptions. */
const SHARED_PAGE = 50;
const SHARED_MAX_ROWS = 200;

const sharedKey = (item: SharedItem) => item.entry.row.key;
const sameShared = (a: SharedItem, b: SharedItem) =>
  a.entry === b.entry && a.now === b.now && a.fable === b.fable && a.onLogin === b.onLogin;

/** A row of `SharedGroup`: the subscription's line inside the `<li>` of the windowed list. */
function SharedRow({ item }: RowProps<SharedItem>) {
  return <Account entry={item.entry} now={item.now} fable={item.fable} onLogin={item.onLogin} as="div" />;
}

/** One group of the subscriptions of other owners (`Accounts`): its heading and its list, named by the heading. The
 *  list is windowed (ADR-086 section 1): the hub lists every subscription the user's sessions may use, never cut
 *  (ADR-788 section 2 l), so a group may be long. */
function SharedGroup({
  title,
  items,
  org,
}: {
  readonly title: ReactNode;
  readonly items: readonly SharedItem[];
  /** The organization of the group, none for the operator's pool. */
  readonly org?: string;
}) {
  const label = useId();
  return (
    <div
      role="group"
      aria-labelledby={label}
      className="pt-1"
      data-testid="subscriptions.shared.group"
      data-org={org ?? 'pool'}
    >
      <span
        id={label}
        className="block pt-1 text-xs font-semibold text-gray-700"
        data-testid="subscriptions.shared.group.title"
      >
        {title}
      </span>
      <WindowedList
        listId="subscriptions.shared"
        items={items}
        getKey={sharedKey}
        Row={SharedRow}
        same={sameShared}
        newest="start"
        page={SHARED_PAGE}
        maxRows={SHARED_MAX_ROWS}
        testId="subscriptions.shared.list"
        className="flex flex-col divide-y divide-gray-100"
      />
    </div>
  );
}

/**
 * The owners of the shared subscriptions of `rows` by record ID (ADR-754): of one shared with an organization the
 * member name that organization's member list shows (`personName` over its verified names, `selectDirectory`); the
 * names of those organizations are pulled as `useDirectory` pulls them, once their log is verified. One name per row,
 * so its line, its bars and every (i) of the page name it alike (`OwnerNames`, `useTexts`); the landing page of "My
 * subscriptions" names the rows of its overview by them as well.
 */
export function useOwnerNames(rows: readonly SubscriptionRow[]): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const owned = rows.flatMap((row) => {
    const org = sharedOrg(row);
    const owner = row.shared?.owner ?? null;
    return org === null || owner === null ? [] : [{ key: row.key, org, owner }];
  });
  const verified = useStore(
    (state) =>
      [...new Set(owned.map((item) => item.org))].filter((org) => orgEntry(state.orgs, org).log !== null).join(' '),
    app.store,
  );
  useEffect(() => {
    for (const org of verified.split(' ').filter((found) => found !== ''))
      pullOnce(app.tasks, org, org, { kinds: PROFILE_KINDS }).catch(() => 0);
  }, [app, verified]);
  // one text, so the store's equality check keeps it while nothing changes
  const named = useStore(
    (state) =>
      JSON.stringify(owned.map((item) => [item.key, personName(t, selectDirectory(item.org)(state), item.owner)])),
    app.store,
  );
  return useMemo(() => new Map(JSON.parse(named) as [string, string][]), [named]);
}

/** The subscriptions of a total that the page lists (a key the browser has not listed yet is left out). */
const members = (totals: Totals, shown: Shown): Entry[] =>
  totals.parts.flatMap((part) => {
    const entry = shown.entries.get(part.key);
    return entry === undefined ? [] : [entry];
  });

/**
 * Level 1: one total – a provider (`subscriptions.provider`) or a category of the page (`subscriptions.section`, its
 * name a heading) – its line, and opened what it holds (`children`). `view`: the total of the subscriptions only to
 * look at (no "usable now", no next release).
 */
function TotalLine({
  prefix,
  title,
  label,
  heading,
  totals,
  shown,
  view,
  fable,
  now,
  attributes,
  children,
}: {
  readonly prefix: 'subscriptions.provider' | 'subscriptions.section';
  /** The name of the total, shown in its button. */
  readonly title: ReactNode;
  /** The name of the total as text (its bar, its (i)). */
  readonly label: string;
  readonly heading: boolean;
  readonly totals: Totals;
  readonly shown: Shown;
  readonly view: boolean;
  /** The switch "Fable" (its (i) names the windows every figure combines). */
  readonly fable: boolean;
  readonly now: number;
  readonly attributes: Readonly<Record<`data-${string}`, string>>;
  /** What it holds, rendered while it is open, with the ID its button controls. */
  readonly children: (id: string) => ReactNode;
}) {
  const { t, age, release, netText } = useTexts();
  const { open, button, id } = useOpen(shown.query);
  const held = members(totals, shown);
  const measured = held.some((entry) => entry.account.measuredAt !== null);
  // how many of them ask their owner to act (a login or a check for humans): those the hub names (`Shown.asking`),
  // never a count of the statuses this browser opened - one rule with the figure "Action needed" (`ownerAsks`)
  const asks = ownerAsks(shown.asking);
  const asking = held.filter((entry) => asks(entry.row)).length;
  const headlineAt = totals.headline?.measuredAt ?? null;
  // the line stands for every subscription it holds, never for one of them (one may carry its name)
  const total = held.length === 1 ? t('subscriptions.total.one') : t('subscriptions.total.many', { n: held.length });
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
          {/* subscriptions that do not verify are never "usable" and in no count: named apart (ADR-082 §9.14) */}
          {totals.unverifiable > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.unverifiable`}>
              {t('subscriptions.unverifiable.count', { n: totals.unverifiable })}
            </span>
          )}
          {asking > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.asking`}>
              {t('subscriptions.asking', { n: asking })}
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
            {t(measured ? 'subscriptions.no-data' : 'subscriptions.not-measured')}
          </span>
        ) : (
          <>
            <Bar free={totals.headline.freePercent} label={`${label} – ${total}`} testId={`${prefix}.bar`} />
            <span className={`${FREE} font-semibold`}>
              <span data-testid={`${prefix}.free`}>{netText(totals.headline.freePercent)}</span>
              <WhyTotal
                name={label}
                totals={totals}
                entries={shown.entries}
                free={totals.headline.freePercent}
                view={view}
                fable={fable}
                testId={`${prefix}.why`}
              />
            </span>
          </>
        )}
      </div>
      {open && children(id)}
    </div>
  );
}

/** Level 1 of a category with more than one provider: one provider and its subscriptions. */
function Provider({
  group,
  shown,
  now,
  onLogin,
  view,
  fable,
}: {
  readonly group: Group;
  readonly shown: Shown;
  readonly now: number;
  readonly onLogin: OnLogin;
  readonly view: boolean;
  readonly fable: boolean;
}) {
  const name = providerName(group.provider);
  return (
    <TotalLine
      prefix="subscriptions.provider"
      title={name}
      label={name}
      heading={false}
      totals={group}
      shown={shown}
      view={view}
      fable={fable}
      now={now}
      attributes={{ 'data-provider': group.provider }}
    >
      {(id) => (
        <Accounts
          totals={group}
          shown={shown}
          now={now}
          fable={fable}
          id={id}
          testId="subscriptions.provider.details"
          onLogin={onLogin}
        />
      )}
    </TotalLine>
  );
}

/** One category of the page with its own total; one provider is named in its line and its subscriptions follow
 *  directly, several each get their line. */
function SectionBlock({
  section,
  shown,
  now,
  fable,
  onLogin,
}: {
  readonly section: Section;
  readonly shown: Shown;
  readonly now: number;
  readonly fable: boolean;
  readonly onLogin: OnLogin;
}) {
  const { t } = useTexts();
  const view = section.category === 'view';
  const name = t(`subscriptions.section.${section.category}`);
  const single = section.groups.length === 1 ? section.groups[0]! : null;
  return (
    <section
      className="flex min-w-0 flex-col rounded border border-gray-200 bg-white px-2 sm:px-3"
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
        totals={section}
        shown={shown}
        view={view}
        fable={fable}
        now={now}
        attributes={{ 'data-category': section.category }}
      >
        {(id) =>
          single !== null ? (
            <Accounts
              totals={single}
              shown={shown}
              now={now}
              fable={fable}
              id={id}
              testId="subscriptions.section.details"
              onLogin={onLogin}
            />
          ) : (
            <div id={id} className="flex flex-col pb-2 pl-3" data-testid="subscriptions.section.details">
              {section.groups.map((group) => (
                <Provider
                  key={group.provider}
                  group={group}
                  shown={shown}
                  now={now}
                  view={view}
                  fable={fable}
                  onLogin={onLogin}
                />
              ))}
            </div>
          )
        }
      </TotalLine>
      <p className="pb-2 text-xs text-gray-600" data-testid="subscriptions.section.hint">
        {t(`subscriptions.section.${section.category}.hint`)}
      </p>
    </section>
  );
}

/** The page: the categories of the summary (`sections`), "DFX Workspace" first, each with its own total. */
export function SectionList({
  sections,
  shown,
  now,
  fable,
  onLogin,
}: {
  readonly sections: readonly Section[];
  readonly shown: Shown;
  readonly now: number;
  /** The switch "Fable" of the variant the sections come from. */
  readonly fable: boolean;
  readonly onLogin: OnLogin;
}) {
  const owners = useOwnerNames([...shown.entries.values()].map((entry) => entry.row));
  return (
    <OwnerNames.Provider value={owners}>
      <div className="flex min-w-0 flex-col gap-3" data-testid="subscriptions.sections">
        {sections.map((section) => (
          <SectionBlock
            key={section.category}
            section={section}
            shown={shown}
            now={now}
            fable={fable}
            onLogin={onLogin}
          />
        ))}
      </div>
    </OwnerNames.Provider>
  );
}
