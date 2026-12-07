// The overview "Who used how much", the sub-page `/subscriptions/usage` of "My subscriptions" (ADR-103,
// `core/subscriptions/usage.ts`, `SubscriptionUsageScreen`; its heading `UsageHeader` is the page's own): per
// subscription a table of the people who used it – tokens (input, output, cache read, cache write, total), sessions,
// the share of the tokens and the estimated share of the quota – for the running 5-hour window, the running week or a
// span the user chooses. The share of the quota is always marked as estimated (the provider measures per
// subscription only). The owner sees every person on their subscriptions; on another person's subscription the user
// sees their own row only. People are named by the names of the active organization (an agent as "Agent of …"),
// oneself as "you". Below, the usage through DFX access per person is taken from the organization's billing (ADR-083)
// with a link to the settings section "Credit and usage". Numbers only, no content. The tables scroll sideways on a
// phone; the page itself never does. Below each person the table lists the person's latest sessions on the
// subscription (ADR-103 section 5; at most `SESSIONS_SHOWN`, a line names how many more the agent tool lists): session,
// first and last use, the task's title where the user reads its workgroup (selected and loaded once for the whole
// list), tokens and requests.
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { loadOrgBilling, type OrgBilling } from '../../core/billing/billing';
import '../../core/i18n/lazy/pulls';
import { requestErrorCode } from '../../core/requests/client';
import type { Selector } from '../../core/store';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { selectDirectory, selectTitle, type Title } from '../../core/tasks/directory';
import { titles as titlesOfTasks, type TitleTarget } from '../../core/tasks/list';
import { cachedSelector } from '../hooks/cachedSelector';
import {
  dayOf,
  formatTokens,
  loadUsage,
  MAX_DAYS,
  PERIODS,
  rangeOf,
  type PersonUsage,
  type SessionUse,
  type SubscriptionUsage,
  type UsageAnswer,
  type UsageFigures,
  type UsagePeriod,
} from '../../core/subscriptions/usage';
import { useStore } from '../hooks/useStore';
import { NoName, personName } from '../names/names';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { PeopleUsage } from '../task-tabs/people';
import { percent, useTexts } from './texts';
import { REFRESH_MS } from './useSubscriptions';
import '../../core/i18n/lazy/subusage';

const DAY_MS = 86_400_000;
const CELL = 'px-2 py-1 text-right tabular-nums whitespace-nowrap';
const COLUMNS = ['input', 'output', 'cache_read', 'cache_write', 'tokens', 'sessions', 'share', 'estimated'] as const;

interface Range {
  readonly from: string;
  readonly to: string;
}

function useUsage(period: UsagePeriod, range: Range) {
  const { app } = useAppEnv();
  const [answer, setAnswer] = useState<{ key: string; value: UsageAnswer } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const span = period === 'range' ? rangeOf(range.from, range.to) : null;
  const since = span?.since ?? null;
  const until = span?.until ?? null;
  const key = `${period}:${since ?? ''}:${until ?? ''}`;
  const invalid = period === 'range' && span === null;
  useEffect(() => {
    if (invalid) return;
    let live = true;
    const read = () =>
      loadUsage(app.tasks, period, since === null || until === null ? undefined : { since, until }).then(
        (value) => {
          if (!live) return;
          setAnswer({ key, value });
          setError(null);
        },
        (failure: unknown) => live && setError(requestErrorCode(failure)),
      );
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, period, since, until, key, invalid, round]);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  return { answer: answer !== null && answer.key === key ? answer.value : null, error, invalid, reload };
}

function Figures({ row, locale }: { readonly row: UsageFigures; readonly locale: string }) {
  return (
    <>
      <td className={CELL}>{formatTokens(row.inputTokens, locale)}</td>
      <td className={CELL}>{formatTokens(row.outputTokens, locale)}</td>
      <td className={CELL}>{formatTokens(row.cacheReadTokens, locale)}</td>
      <td className={CELL}>{formatTokens(row.cacheWriteTokens, locale)}</td>
      <td className={CELL} data-testid="subusage.tokens">
        {formatTokens(row.tokens, locale)}
      </td>
      <td className={CELL}>{row.sessions}</td>
    </>
  );
}

function PersonRow({ person, name }: { readonly person: PersonUsage; readonly name: string }) {
  const { t, locale } = useTexts();
  return (
    <tr className="border-t border-gray-200" data-testid="subusage.person" data-user={person.userId}>
      <th scope="row" className="px-2 py-1 text-left font-normal whitespace-nowrap">
        {name}
      </th>
      <Figures row={person} locale={locale} />
      <td className={CELL}>{percent(person.tokenShare * 100)}</td>
      <td className={CELL} data-testid="subusage.estimated">
        {person.estimatedPercent === null
          ? '—'
          : t('subusage.estimated', { percent: percent(person.estimatedPercent) })}
      </td>
    </tr>
  );
}

/** The sessions shown below one person: a fixed small bound, the latest uses (the agent tool lists every session of
 * the span, `subscriptions usage`). */
export const SESSIONS_SHOWN = 10;

/** Task ID → the title of every readable task of the shown session rows (`titlesOf`). */
type Titles = ReadonlyMap<string, Title>;
const MISSING: Title = { status: 'missing' };

/** The tasks of the shown session rows the user reads, each once (their titles are selected and loaded per list). */
export function titlesOf(answer: UsageAnswer | null): TitleTarget[] {
  const found = new Map<string, TitleTarget>();
  for (const usage of answer?.subscriptions ?? []) {
    for (const person of usage.people) {
      for (const use of person.bySession.slice(0, SESSIONS_SHOWN)) {
        if (use.readable && use.taskId !== null && use.wgId !== null && use.orgId !== null)
          found.set(use.taskId, { org_id: use.orgId, wg_id: use.wgId, task_id: use.taskId, title_event_id: null });
      }
    }
  }
  return [...found.values()];
}

/** Task ID → title of the given tasks (by the title event a known task row names, else the newest verified one);
 * recomputed only when the task rows or one of their workgroup scopes changed (one store subscription per list, ADR-086
 * section 1). */
function titlesSelector(targets: readonly TitleTarget[]): Selector<Titles> {
  return cachedSelector(
    (state) => [state.tasks.tasks, ...targets.map((target) => state.events[target.wg_id])],
    (state) =>
      new Map(
        targets.map((target) => {
          const named = state.tasks.tasks[target.task_id]?.title_event_id ?? null;
          return [target.task_id, selectTitle(target.wg_id, target.task_id, named)(state)];
        }),
      ),
  );
}

/** The task of a session row: its title where the user reads the workgroup, else what the user may know of it. */
function taskText(t: ReturnType<typeof useTexts>['t'], use: SessionUse, titles: Titles): string {
  if (use.taskId === null) return t('subusage.session.gone');
  if (!use.readable) return t('subusage.session.unreadable');
  const title = titles.get(use.taskId) ?? MISSING;
  if (title.status === 'verified') return title.text;
  return title.status === 'missing' ? t('pulls.task.loading') : t('pulls.task.unverifiable', { code: title.code });
}

/** The rows of a person's latest sessions below the person (ADR-103 section 5), the latest use first. */
function SessionRows({ person, titles }: { readonly person: PersonUsage; readonly titles: Titles }) {
  const { t, locale } = useTexts();
  const when = (at: number) => new Date(at).toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' });
  const more = person.bySession.length - SESSIONS_SHOWN;
  return (
    <>
      {person.bySession.slice(0, SESSIONS_SHOWN).map((use) => (
        <tr
          key={use.sessionId}
          className="text-gray-700"
          data-testid="subusage.session"
          data-session={use.sessionId}
          data-user={person.userId}
        >
          <th scope="row" className="py-1 pr-2 pl-6 text-left font-normal">
            {t('subusage.session', {
              session: use.sessionId.slice(0, 8),
              first: when(use.firstAt),
              last: when(use.lastAt),
            })}{' '}
            <span data-testid="subusage.session.task">{taskText(t, use, titles)}</span>
          </th>
          <td className={CELL}>{formatTokens(use.inputTokens, locale)}</td>
          <td className={CELL}>{formatTokens(use.outputTokens, locale)}</td>
          <td className={CELL}>{formatTokens(use.cacheReadTokens, locale)}</td>
          <td className={CELL}>{formatTokens(use.cacheWriteTokens, locale)}</td>
          <td className={CELL}>{formatTokens(use.tokens, locale)}</td>
          <td className={CELL} colSpan={3}>
            {t('subusage.session.requests', { requests: use.requests })}
          </td>
        </tr>
      ))}
      {/* the hub cuts after 500 sessions, far more than are shown here: a cut list always has more */}
      {more > 0 && (
        <tr data-testid="subusage.session.more" data-cut={person.bySessionTruncated ? 'yes' : 'no'}>
          <td colSpan={COLUMNS.length + 1} className="py-1 pr-2 pl-6 text-sm text-gray-700">
            {t('subusage.session.more', { count: more })}
            {person.bySessionTruncated && ` ${t('subusage.session.cut')}`}
          </td>
        </tr>
      )}
    </>
  );
}

function UsageTable({
  usage,
  title,
  name,
  titles,
}: {
  readonly usage: SubscriptionUsage;
  readonly title: string;
  readonly name: (id: string) => string;
  readonly titles: Titles;
}) {
  const { t, locale } = useTexts();
  return (
    <div
      className="overflow-x-auto rounded border border-gray-200 bg-white"
      // the table scrolls sideways on a phone: keyboard users reach it, and it is named (axe scrollable-region-focusable)
      tabIndex={0}
      role="region"
      aria-label={title}
      data-testid="subusage.table"
    >
      <table className="w-full min-w-[48rem] text-left text-sm">
        <thead className="bg-gray-100">
          <tr>
            <th scope="col" className="px-2 py-1 font-semibold whitespace-nowrap">
              {t('subusage.col.person')}
            </th>
            {COLUMNS.map((column) => (
              <th key={column} scope="col" className="px-2 py-1 text-right font-semibold whitespace-nowrap">
                {t(`subusage.col.${column}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {usage.people.map((person) => (
            <Fragment key={person.userId}>
              <PersonRow person={person} name={name(person.userId)} />
              <SessionRows person={person} titles={titles} />
            </Fragment>
          ))}
        </tbody>
        {usage.total !== null && usage.people.length > 1 && (
          <tfoot>
            <tr className="border-t-2 border-gray-300 font-semibold" data-testid="subusage.total">
              <th scope="row" className="px-2 py-1 text-left">
                {t('subusage.total')}
              </th>
              <Figures row={usage.total} locale={locale} />
              <td className={CELL}>{percent(100)}</td>
              <td className={CELL}>
                {usage.measured === null
                  ? '—'
                  : t('subusage.estimated', { percent: percent(usage.measured.usedPercent) })}
              </td>
            </tr>
          </tfoot>
        )}
      </table>
    </div>
  );
}

function SubscriptionBlock({
  usage,
  title,
  shared,
  name,
  now,
  titles,
}: {
  readonly usage: SubscriptionUsage;
  readonly title: string;
  /** Another owner's subscription the user's sessions may use (ADR-703): its ID beside the sentence (ADR-073). */
  readonly shared: boolean;
  readonly name: (id: string) => string;
  readonly now: number;
  readonly titles: Titles;
}) {
  const { t, locale, age } = useTexts();
  const when = (at: number) => new Date(at).toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' });
  return (
    <section
      className="flex min-w-0 flex-col gap-1"
      data-testid="subusage.subscription"
      data-key={usage.subscriptionId}
      data-own={usage.own ? 'yes' : 'no'}
    >
      <h2 className="font-semibold">
        {shared ? <NoName t={t} text={t('subscriptions.shared.name')} id={usage.subscriptionId} showId /> : title}
      </h2>
      <p className="text-sm text-gray-700">
        {t('subusage.span', { since: when(usage.since), until: when(usage.until) })}
      </p>
      <p className="text-sm text-gray-700" data-testid="subusage.measured">
        {usage.measured !== null
          ? t('subusage.measured', {
              percent: percent(usage.measured.usedPercent),
              age: age(usage.measured.fetchedAt, now),
            })
          : t('subusage.measured.none')}
      </p>
      {!usage.own && <p className="text-sm text-gray-700">{t('subusage.foreign.note')}</p>}
      {usage.people.length === 0 ? (
        <p className="text-sm text-gray-700" data-testid="subusage.none">
          {t('subusage.none')}
        </p>
      ) : (
        <UsageTable usage={usage} title={title} name={name} titles={titles} />
      )}
    </section>
  );
}

function DfxAccess({ org }: { readonly org: string | null }) {
  const { app } = useAppEnv();
  const { t } = useTexts();
  const [billing, setBilling] = useState<{ org: string; value: OrgBilling } | null>(null);
  useEffect(() => {
    if (org === null) return;
    let live = true;
    // the billing of an older hub or a refused read leaves the link only
    loadOrgBilling(app.tasks, org).then(
      (value) => live && setBilling({ org, value }),
      () => undefined,
    );
    return () => {
      live = false;
    };
  }, [app, org]);
  const people = billing !== null && billing.org === org ? billing.value.people : null;
  return (
    <section className="flex flex-col gap-1" data-testid="subusage.dfx">
      <h2 className="font-semibold">{t('subusage.dfx.title')}</h2>
      <p className="text-sm text-gray-700">{t('subusage.dfx.intro')}</p>
      {org === null && <p className="text-sm text-gray-700">{t('subusage.dfx.none')}</p>}
      {org !== null && people !== null && <PeopleUsage org={org} rows={people} testId="subusage.dfx.people" />}
      <Link
        className="flex min-h-11 items-center self-start underline"
        to="/settings#billing"
        data-testid="subusage.dfx.link"
      >
        {t('subusage.dfx.link')}
      </Link>
    </section>
  );
}

/** The ID of the heading of the sub-page that names this overview (`UsageHeader`). */
export const USAGE_TITLE_ID = 'subusage-title';

/** The heading and the explanation of "Who used how much": the sub-page's own, shown also while it loads. */
export function UsageHeader() {
  const { t } = useTexts();
  return (
    <header className="flex flex-col gap-1">
      <h1 id={USAGE_TITLE_ID} className="text-2xl font-semibold">
        {t('subusage.title')}
      </h1>
      <p className="text-sm text-gray-700">{t('subusage.intro')}</p>
    </header>
  );
}

export function UsageOverview({ rows, now }: { readonly rows: readonly SubscriptionRow[]; readonly now: number }) {
  const { app } = useAppEnv();
  const { t, rowName, sharedName } = useTexts();
  const reason = useReason();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(org ?? ''), app.store);
  const [period, setPeriod] = useState<UsagePeriod>('five_hour');
  const [range, setRange] = useState<Range>(() => ({ from: dayOf(Date.now() - 6 * DAY_MS), to: dayOf(Date.now()) }));
  const { answer, error, invalid, reload } = useUsage(period, range);
  // the titles of the shown sessions' tasks: one store subscription and one load for the whole list (ADR-086 section 1)
  const targets = useMemo(() => titlesOf(answer), [answer]);
  const titles = useStore(
    useMemo(() => titlesSelector(targets), [targets]),
    app.store,
  );
  useEffect(() => {
    if (targets.length > 0) void titlesOfTasks(app.tasks, targets);
  }, [app, targets]);
  const name = (id: string) => (id === me ? t('subusage.you') : personName(t, directory, id));
  const byKey = new Map(rows.map((row) => [row.key, row]));
  // a further subscription of another owner is never named by its owner (ADR-703), also one the list does not hold
  // (cut by its bound, or no longer shared); another person's own one is (ADR-103 section 3)
  const shared = (usage: SubscriptionUsage) => !usage.own && !usage.primary;
  const title = (usage: SubscriptionUsage) => {
    if (shared(usage)) return sharedName(usage.subscriptionId);
    const row = byKey.get(usage.subscriptionId);
    if (row !== undefined) return rowName(row);
    return usage.own
      ? t('subscriptions.unnamed')
      : t('subusage.foreign', { name: personName(t, directory, usage.ownerId) });
  };
  return (
    <section className="flex min-w-0 flex-col gap-3" data-testid="subusage.section" aria-labelledby={USAGE_TITLE_ID}>
      <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <legend className="sr-only">{t('subusage.period')}</legend>
        {PERIODS.map((value) => (
          <label key={value} className="flex min-h-11 items-center gap-2">
            <input
              type="radio"
              name="subusage-period"
              value={value}
              checked={period === value}
              onChange={() => setPeriod(value)}
              className="h-4 w-4"
              data-testid={`subusage.period.${value}`}
            />
            {t(`subusage.period.${value}`)}
          </label>
        ))}
      </fieldset>
      {period === 'range' && (
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <label className="flex min-h-11 items-center gap-2">
            {t('subusage.from')}
            <input
              type="date"
              value={range.from}
              onChange={(event) => setRange({ ...range, from: event.target.value })}
              className="rounded border border-gray-400 px-2 py-1"
              data-testid="subusage.from"
            />
          </label>
          <label className="flex min-h-11 items-center gap-2">
            {t('subusage.to')}
            <input
              type="date"
              value={range.to}
              onChange={(event) => setRange({ ...range, to: event.target.value })}
              className="rounded border border-gray-400 px-2 py-1"
              data-testid="subusage.to"
            />
          </label>
        </div>
      )}
      <p className="text-sm text-gray-700" role="note" data-testid="subusage.estimate-note">
        {period === 'range' ? t('subusage.measured.range') : t('subusage.estimate.note')}
      </p>
      {invalid && (
        <p role="alert" data-testid="subusage.range-invalid">
          {t('subusage.range.invalid', { days: MAX_DAYS })}
        </p>
      )}
      {!invalid && error !== null && (
        <p role="alert" data-testid="subusage.load-failed" data-code={error}>
          {t('subusage.load-failed', { reason: reason(error) })}{' '}
          <button type="button" className="min-h-11 underline" onClick={reload} data-testid="subusage.reload">
            {t('subusage.reload')}
          </button>
        </p>
      )}
      {!invalid && error === null && answer === null && <p data-testid="subusage.loading">{t('subusage.loading')}</p>}
      {!invalid && answer !== null && answer.subscriptions.length === 0 && (
        <p className="text-gray-700" data-testid="subusage.empty">
          {t('subusage.empty')}
        </p>
      )}
      {!invalid &&
        answer !== null &&
        answer.subscriptions.map((usage) => (
          <SubscriptionBlock
            key={usage.subscriptionId}
            usage={usage}
            title={title(usage)}
            shared={shared(usage)}
            name={name}
            now={now}
            titles={titles}
          />
        ))}
      <DfxAccess org={org} />
    </section>
  );
}
