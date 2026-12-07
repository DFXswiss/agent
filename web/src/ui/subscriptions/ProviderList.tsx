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
//    usable subscription – and is in no total of the first level (counted apart as "n not verifiable"). The
//    subscriptions of other owners the user's sessions may use (ADR-703, `source` `shared`) follow the own ones apart,
//    under "Used by your tasks, owned by others"; on the page their third level adds the user's own use and tasks.
// 3. A click on a subscription opens its details: the counted windows one by one (5 hours, week; a token file its
//    binding one), each with what is left, a bar and its reset as time of day and time to it, and the source and age of
//    its measurement; on the page also what the table showed before it was removed (2026-12-02: every piece of
//    information once): status, note, use, listed, plan and changed, and the way to the settings where it is renamed,
//    noted, its use set, logged out and removed.
// Every figure has its (i) (`Why`): how exactly it is computed, with the numbers of its line. The lines open and close
// with a button (`aria-expanded`), so the buttons of a line – its (i), its login – are not nested in another control.
// Nothing missing is shown as 0 %. Used by the card of the home page (`ProviderList`) and by the full page
// (`SectionList`, `full`).
import { type ReactNode, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  accountFree,
  asksOwner,
  factors,
  type Factor,
  freeLevel,
  loginPath,
  type ProviderGroup,
  type Section,
  type SharedTask,
  type SharedUse,
  type SubscriptionRow,
  type Totals,
  unverifiable,
  viewOnly,
} from '../../core/subscriptions/subscriptions';
import { useI18n } from '../i18n';
import { NoName } from '../names/names';
import { TaskLink } from '../pulls/PullRow';
import { OLD_MS, percent, useTexts, useWhen } from './texts';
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
 * The platform at work (`renewing`) has no button. Used by the provider list (card and page) and the home page's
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
              <Link to={loginPath(row)} className={ACTION} data-testid="subscriptions.need.action">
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

/**
 * Why a subscription is "not verifiable" (ADR-082 section 9.14): that it is never usable and offered to no session,
 * and what the error catalog (06-web.md section 2.5) says about its code – for `author_not_writer` the one step that
 * re-signs a record a replaced agent of the user wrote last. The status with the code stands once, in place of the
 * figure (`subscriptions.account.none`). Nothing for any other subscription.
 */
export function UnverifiableLine({ row }: { readonly row: SubscriptionRow }) {
  const { t, error } = useI18n();
  if (!unverifiable(row)) return null;
  const code = String(row.code);
  const reason = error(code);
  return (
    <span className="flex min-w-0 flex-col" data-testid="subscriptions.unverifiable" data-code={code}>
      <span className="text-xs text-gray-700" data-testid="subscriptions.unverifiable.why">
        {t('subscription-login.status.unverifiable')}. {reason.body} {reason.action}
      </span>
    </span>
  );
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

/** Who may use a subscription besides its owner: own sessions, the pool, organizations, or "measure only". */
function sharing(t: ReturnType<typeof useTexts>['t'], row: SubscriptionRow): string {
  if (row.use === null) return '—';
  if (row.use === 'own') return t('subscriptions.use.own');
  const parts = [
    ...(row.use.pool ? [t('subscriptions.use.pool')] : []),
    ...(row.use.orgs.length > 0 ? [t('subscriptions.use.orgs', { n: row.use.orgs.length })] : []),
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
  row,
  now,
  onLogin,
  full,
  fable,
}: {
  readonly row: SubscriptionRow;
  readonly now: number;
  readonly onLogin?: OnLogin;
  readonly full: boolean;
  /** The switch "Fable" (its (i) names the windows the figure combines). */
  readonly fable: boolean;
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
  // one only to look at is never "usable" and never red: it shows what is left and when it resets; on the page its
  // category says so, the card marks it
  const only = viewOnly(row);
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
                  <span className="font-medium">
                    {/* another owner's subscription: a sentence, its ID as a small second line to tell them apart
                        (ADR-073 `NoName`, ADR-703) */}
                    {row.source === 'shared' ? (
                      <NoName t={t} text={t('subscriptions.shared.name')} id={row.key} showId />
                    ) : (
                      name
                    )}
                  </span>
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
              <NeedLine row={row} now={now} {...(onLogin !== undefined && { onLogin })} />
              <UnverifiableLine row={row} />
              {/* a further subscription without a token logs in again (on the page), also one that keeps its last
                  measurement */}
              {onLogin !== undefined && row.status === 'not_logged_in' && row.source === 'record' && !row.primary && (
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
              {none === 'status'
                ? t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })
                : t(`subscriptions.${none}`)}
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
        </div>
        {open && (
          <div id={id} className="flex flex-col pb-2" data-testid="subscriptions.account.windows">
            {windows.map((factor) => (
              <AccountWindow key={factor.window} row={row} account={name} factor={factor} now={now} />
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
            {full && (
              <>
                <dl
                  className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-3 gap-y-0.5 pt-1 pl-10 text-xs"
                  data-testid="subscriptions.account.facts"
                >
                  {/* the status where the line does not say it already (its need, or in place of the figure) */}
                  {row.need === null && none !== 'status' && (
                    <Fact name="status">{t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })}</Fact>
                  )}
                  <Fact name="note">{row.note ?? '—'}</Fact>
                  <Fact name="use">{sharing(t, row)}</Fact>
                  <Fact name="listed">{t(`subscriptions.source.${row.source}`)}</Fact>
                  <Fact name="plan">{row.state ?? '—'}</Fact>
                  <Fact name="changed">{row.changedAt === null ? '—' : age(row.changedAt, now)}</Fact>
                </dl>
                {row.shared !== undefined && <Mine use={row.shared} />}
                {row.source === 'record' && (
                  <Link
                    // the own subscription where its login lives (`loginPath`), a further one in its section, the
                    // same form of address
                    to={row.primary ? loginPath(row) : '/settings#subscription-logins'}
                    className="ml-10 inline-flex min-h-11 items-center self-start text-xs text-blue-800 underline"
                    data-testid="subscriptions.account.manage"
                  >
                    {t(row.primary ? 'subscriptions.manage.own' : 'subscriptions.manage')}
                  </Link>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </li>
  );
}

/** One task of the user on another owner's subscription: the task link of the pull requests (its verified title, its
 *  page) and how many of its sessions used it. */
function SharedTaskLine({ task }: { readonly task: SharedTask }) {
  const { t } = useTexts();
  return (
    <li data-testid="subscriptions.account.mine.task" data-task={task.taskId}>
      <TaskLink org={task.orgId} task={task.taskId} />
      <span className="text-gray-700"> · {t('subscriptions.mine.task.sessions', { n: task.sessions.length })}</span>
    </li>
  );
}

/** Level 3 of another owner's subscription (ADR-703): the user's own use of it per running window – tokens, sessions,
 *  the share of the tokens and the estimated share of the quota – and the user's tasks on it. */
function Mine({ use }: { readonly use: SharedUse }) {
  const { t, windowName } = useTexts();
  return (
    <div className="flex flex-col pt-1 pl-10 text-xs" data-testid="subscriptions.account.mine">
      <span className="font-semibold">{t('subscriptions.mine.title')}</span>
      <ul>
        {use.windows.map((found) => (
          <li key={found.window} data-testid="subscriptions.account.mine.window" data-window={found.window}>
            {t('subscriptions.mine.window', {
              window: windowName(found.window === 'week' ? 'seven_day' : 'five_hour'),
              tokens: found.tokens,
              sessions: found.sessions,
              share: percent(found.tokenShare * 100),
            })}
            {found.estimatedPercent !== null &&
              ` · ${t('subscriptions.mine.estimated', { p: percent(found.estimatedPercent) })}`}
          </li>
        ))}
      </ul>
      {use.tasks.length === 0 ? (
        <span data-testid="subscriptions.account.mine.none">{t('subscriptions.mine.none')}</span>
      ) : (
        <>
          <span>{t('subscriptions.mine.tasks')}</span>
          <ul>
            {use.tasks.map((task) => (
              <SharedTaskLine key={task.taskId} task={task} />
            ))}
          </ul>
        </>
      )}
      {use.tasksTruncated && (
        <span data-testid="subscriptions.account.mine.truncated">{t('subscriptions.mine.tasks.truncated')}</span>
      )}
    </div>
  );
}

/** The subscriptions of a total (level 2): the user's own first, then apart those of other owners the user's sessions
 *  may use (ADR-703, "Used by your tasks, owned by others") – they count in the same total. */
function Accounts({
  rows,
  now,
  onLogin,
  full,
  fable,
  id,
  testId,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly now: number;
  readonly onLogin?: OnLogin;
  readonly full: boolean;
  readonly fable: boolean;
  readonly id: string;
  readonly testId: string;
}) {
  const { t } = useTexts();
  const label = useId();
  const items = (found: readonly SubscriptionRow[]) =>
    found.map((row) => (
      <Account
        key={row.key}
        row={row}
        now={now}
        full={full}
        fable={fable}
        {...(onLogin !== undefined && { onLogin })}
      />
    ));
  const own = rows.filter((row) => row.source !== 'shared');
  const shared = rows.filter((row) => row.source === 'shared');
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
        {/* every shared row carries `shared` (`sharedRows`) */}
        {shared.some((row) => row.shared!.truncated) && (
          <span className="block text-xs font-semibold text-amber-900" data-testid="subscriptions.shared.truncated">
            {t('subscriptions.shared.truncated')}
          </span>
        )}
        <ul aria-labelledby={label} className="flex flex-col divide-y divide-gray-100">
          {items(shared)}
        </ul>
      </div>
    </div>
  );
}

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
  view,
  fable,
  full,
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
  readonly view: boolean;
  /** The switch "Fable" (its (i) names the windows every figure combines). */
  readonly fable: boolean;
  readonly full: boolean;
  readonly now: number;
  readonly attributes: Readonly<Record<`data-${string}`, string>>;
  /** What it holds, rendered while it is open, with the ID its button controls. */
  readonly children: (id: string) => ReactNode;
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
          {/* subscriptions that do not verify are never "usable" and in no count: named apart (ADR-082 §9.14) */}
          {totals.unverifiable > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.unverifiable`}>
              {t('subscriptions.unverifiable.count', { n: totals.unverifiable })}
            </span>
          )}
          {totals.asking > 0 && (
            <span className="shrink-0 text-xs font-semibold text-red-800" data-testid={`${prefix}.asking`}>
              {t('subscriptions.asking', { n: totals.asking })}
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
      </div>
      {open && children(id)}
    </div>
  );
}

/** Level 1 of the card (and of a category with more than one provider): one provider and its subscriptions. */
function Provider({
  group,
  now,
  onLogin,
  view,
  fable,
  full,
}: {
  readonly group: ProviderGroup;
  readonly now: number;
  readonly onLogin?: OnLogin;
  readonly view: boolean;
  readonly fable: boolean;
  readonly full: boolean;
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
        // the card has no switch "Fable": it counts as the page with it off (ADR-091 section 3a)
        <Provider key={group.provider} group={group} now={now} view={false} fable={false} full={false} />
      ))}
    </div>
  );
}

/** One category of the page with its own total; one provider is named in its line and its subscriptions follow
 *  directly, several each get their line. */
function SectionBlock({
  section,
  now,
  fable,
  onLogin,
}: {
  readonly section: Section;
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
            {single !== null && <span className="font-normal text-gray-700"> · {single.name}</span>}
          </>
        }
        label={name}
        heading
        totals={section}
        view={view}
        fable={fable}
        full
        now={now}
        attributes={{ 'data-category': section.category }}
      >
        {(id) =>
          single !== null ? (
            <Accounts
              rows={single.rows}
              now={now}
              full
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
                  now={now}
                  view={view}
                  fable={fable}
                  full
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

/** The page: the categories (`sections`), "DFX Workspace" first, each with its own total. */
export function SectionList({
  sections,
  now,
  fable,
  onLogin,
}: {
  readonly sections: readonly Section[];
  readonly now: number;
  /** The switch "Fable" the sections were computed with (`forFable`). */
  readonly fable: boolean;
  readonly onLogin: OnLogin;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-3" data-testid="subscriptions.sections">
      {sections.map((section) => (
        <SectionBlock key={section.category} section={section} now={now} fable={fable} onLogin={onLogin} />
      ))}
    </div>
  );
}
