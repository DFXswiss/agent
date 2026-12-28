// The people of one subscription on its page of "Who used how much" (`/subscriptions/usage/:subscription`, ADR-103,
// calm pages ADR-796): what the page says about the subscription as a whole (`UsageFacts`: the span, the measured use
// of its window with the time of the reading and of the reset, that another person's subscription outside the
// workspace shows the user's own use only and one of the workspace the use of every member of its organizations
// (ADR-896), the total) and one person as a row (`PersonRow`): name, tokens in total, the share of the tokens as a bar
// and the estimated share of the quota (always marked as estimated; the provider measures per subscription only).
// Detail only on request: the tokens by kind (input, output, cache read, cache write, total) and the number of
// sessions behind one disclosure, the person's sessions behind another (ADR-103 section 5) – the ten with the latest
// use, and with more of them the link with the hub's number to their list page
// (`/subscriptions/usage/:subscription/people/:person`, `SubscriptionUsageScreen.tsx`), which lists what the hub names
// (at most 500 per person; it says when it cut the list). A session is the task's title where the user reads its
// workgroup (selected and loaded once per list), else what the user may know of it, the last and the first use, tokens
// and requests; the session's ID behind the copy control.
import { useEffect, useMemo } from 'react';
import '../../core/i18n/lazy/pulls';
import { exactTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import { formatPercent } from '../../core/monitoring/units';
import { PREVIEW } from '../../core/org/pages';
import type { Selector } from '../../core/store';
import {
  formatTokens,
  type PersonUsage,
  type SessionUse,
  type SubscriptionUsage,
  type UsageFigures,
} from '../../core/subscriptions/usage';
import { barLevel, TOKEN_PARTS, tokenPart } from '../../core/subscriptions/usage-view';
import { selectTitle, type Title } from '../../core/tasks/directory';
import { titles as titlesOfTasks, type TitleTarget } from '../../core/tasks/list';
import { keyedTitle } from '../../core/work/label';
import { Disclosure } from '../calm/Disclosure';
import { NameWithId } from '../calm/NameWithId';
import { Overview, OverviewList } from '../calm/Overview';
import { TimeLabel } from '../calm/TimeLabel';
import { UsageBar } from '../calm/UsageBar';
import { cachedSelector } from '../hooks/cachedSelector';
import { useStore } from '../hooks/useStore';
import type { RowProps } from '../lists/WindowedList';
import { useAppEnv } from '../shell/context';
import { useWorkTasksOf } from '../work/hooks';
import { useTexts } from './texts';
import { BAR_TONE } from './UsageParts';
import '../../core/i18n/lazy/subusage';

type Tokens = Pick<UsageFigures, 'inputTokens' | 'outputTokens' | 'cacheReadTokens' | 'cacheWriteTokens' | 'tokens'>;

/** The tokens by kind, each with its name (and the sessions of a person or a total). */
function TokenBreakdown({ figures, sessions }: { readonly figures: Tokens; readonly sessions?: number }) {
  const { t, locale } = useTexts();
  return (
    <dl
      className="grid min-w-0 grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-0.5 text-sm"
      data-testid="subusage.tokens.parts"
    >
      {TOKEN_PARTS.map((part) => (
        <div key={part} className="contents" data-part={part}>
          <dt className="text-gray-600">{t(`subusage.col.${part}`)}</dt>
          <dd className="tabular-nums">{formatTokens(tokenPart(figures, part), locale)}</dd>
        </div>
      ))}
      {sessions !== undefined && (
        <div className="contents" data-part="sessions">
          <dt className="text-gray-600">{t('subusage.col.sessions')}</dt>
          <dd className="tabular-nums">{formatNumber(sessions, locale)}</dd>
        </div>
      )}
    </dl>
  );
}

/** A share of the quota as the page writes an estimate ("≈ 30 %"), a dash without a measured window. */
function Estimated({ percent, testId }: { readonly percent: number | null; readonly testId: string }) {
  const { t, locale } = useTexts();
  return (
    <span data-testid={testId}>
      {percent === null ? '–' : t('subusage.estimated', { percent: formatPercent(percent / 100, locale) })}
    </span>
  );
}

/** What the page says about the subscription as a whole (module comment). */
export function UsageFacts({
  usage,
  name,
  shared,
  now,
}: {
  readonly usage: SubscriptionUsage;
  readonly name: string;
  /** A further subscription of another owner: its ID behind the copy control (ADR-073, ADR-703). */
  readonly shared: boolean;
  readonly now: number;
}) {
  const { t, locale } = useTexts();
  const when = (at: number) => exactTime(at, { locale, timeZone: localTimeZone() });
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      data-testid="subusage.subscription"
      data-key={usage.subscriptionId}
      data-own={usage.own ? 'yes' : 'no'}
    >
      {shared && (
        <p className="text-sm text-gray-700">
          <NameWithId name={name} id={usage.subscriptionId} testId="subusage.subscription.id" />
        </p>
      )}
      <p className="text-sm text-gray-700" data-testid="subusage.span">
        {t('subusage.span', { since: when(usage.since), until: when(usage.until) })}
      </p>
      {usage.measured === null ? (
        <p className="text-sm text-gray-700" data-testid="subusage.measured">
          {t('subusage.row.unmeasured')}
        </p>
      ) : (
        <div className="flex min-w-0 flex-col gap-1" data-testid="subusage.measured">
          {/* a row of its own: the bar's basis is a width (in this column it would be a height of empty space) */}
          <div className="flex min-w-0">
            <UsageBar
              share={usage.measured.usedPercent / 100}
              label={t('subusage.row.bar', { name })}
              tone={BAR_TONE[barLevel(usage.measured.usedPercent)]}
              testId="subusage.measured.used"
            />
          </div>
          <p className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700">
            <span>
              {t('subusage.measured.at')} <TimeLabel at={usage.measured.fetchedAt} now={now} testId="subusage.read" />
            </span>
            <span>
              {t('subusage.row.reset')}{' '}
              <TimeLabel at={usage.measured.resetsAt} variant="until" now={now} testId="subusage.reset" />
            </span>
          </p>
        </div>
      )}
      {/* another owner's outside the workspace: the user's own use only; of the workspace every person (ADR-896) */}
      {!usage.own && !usage.workspace && (
        <p className="text-sm text-gray-700" data-testid="subusage.foreign">
          {t('subusage.foreign.note')}
        </p>
      )}
      {usage.workspace && (
        <p className="text-sm text-gray-700" data-testid="subusage.workspace">
          {t('subusage.workspace.note')}
        </p>
      )}
      {usage.people.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="subusage.none">
          {t('subusage.none')}
        </p>
      )}
      {usage.total !== null && usage.people.length > 1 && (
        <div className="flex min-w-0 flex-col" data-testid="subusage.total">
          <p className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm">
            <span className="font-semibold">{t('subusage.total')}</span>
            <span className="tabular-nums" data-testid="subusage.total.tokens">
              {t('subusage.tokens', { tokens: formatTokens(usage.total.tokens, locale) })}
            </span>
            <span className="text-gray-700">
              {t('subusage.col.estimated')}:{' '}
              <Estimated percent={usage.measured?.usedPercent ?? null} testId="subusage.total.estimated" />
            </span>
          </p>
          <Disclosure summary={t('subusage.tokens.detail')} testId="subusage.total.detail">
            <TokenBreakdown figures={usage.total} sessions={usage.total.sessions} />
          </Disclosure>
        </div>
      )}
    </section>
  );
}

/** One person of the page's list. */
export interface PersonItem {
  /** The address of the list page of the person's sessions. */
  readonly sessionsTo: string;
  readonly person: PersonUsage;
  readonly name: string;
}

export const personKey = (item: PersonItem): string => item.person.userId;
export const personText = (item: PersonItem): string => item.name;
export const personAttributes = (item: PersonItem) => ({
  'data-testid': 'subusage.person',
  'data-user': item.person.userId,
});

/** Task ID → the title of every readable task of a list of sessions. */
type Titles = ReadonlyMap<string, Title>;
const MISSING: Title = { status: 'missing' };
const NO_SESSIONS: readonly SessionUse[] = [];

/** The tasks of `sessions` the user reads, each once (their titles are selected and loaded per list). */
export function titlesOf(sessions: readonly SessionUse[]): TitleTarget[] {
  const found = new Map<string, TitleTarget>();
  for (const use of sessions) {
    if (use.readable && use.taskId !== null && use.wgId !== null && use.orgId !== null)
      found.set(use.taskId, { org_id: use.orgId, wg_id: use.wgId, task_id: use.taskId, title_event_id: null });
  }
  return [...found.values()];
}

/** Task ID → title of the given tasks (by the title event a known task row names, else the newest verified one);
 * recomputed only when the task rows or one of their workgroup scopes changed (one store subscription per list, ADR-086
 * section 1). */
function titlesSelector(targets: readonly TitleTarget[]): Selector<Titles> {
  return cachedSelector(
    (state) => [
      state.tasks.tasks,
      ...targets.map((target) => state.events[target.wg_id]),
      // work management: the switch and the key prefixes of the organizations (ADR-906 section 2; WM-06)
      state.config,
      state.orgs,
      ...targets.map((target) => state.events[target.org_id]),
    ],
    (state) =>
      new Map(
        targets.map((target) => {
          const named = state.tasks.tasks[target.task_id]?.title_event_id ?? null;
          const title = selectTitle(target.wg_id, target.task_id, named)(state);
          // while work management is on, the task's key (or handle) stands before its title
          const keyed: Title =
            title.status === 'verified'
              ? { status: 'verified', text: keyedTitle(state, target.task_id, title.text) }
              : title;
          return [target.task_id, keyed];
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

/** One session of the opened list: its use and the text of its task. */
export interface SessionItem {
  readonly use: SessionUse;
  readonly task: string;
  readonly user: string;
}

export const sessionKey = (item: SessionItem): string => item.use.sessionId;
export const sameSession = (a: SessionItem, b: SessionItem): boolean => a.use === b.use && a.task === b.task;
export const sessionText = (item: SessionItem): string => item.task;
export const sessionAttributes = (item: SessionItem) => ({
  'data-testid': 'subusage.session',
  'data-session': item.use.sessionId,
  'data-user': item.user,
});

export function SessionRow({ item }: RowProps<SessionItem>) {
  const { t, locale } = useTexts();
  const { use } = item;
  return (
    <div className="flex min-w-0 flex-col gap-0.5 text-sm">
      <NameWithId name={item.task} id={use.sessionId} testId="subusage.session.task" />
      <span className="flex min-w-0 flex-wrap items-center gap-x-4 text-gray-700">
        <span>
          {t('subusage.session.last')} <TimeLabel at={use.lastAt} testId="subusage.session.last" />
        </span>
        <span>
          {t('subusage.session.first')} <TimeLabel at={use.firstAt} variant="exact" testId="subusage.session.first" />
        </span>
      </span>
      <span className="min-w-0 text-gray-700 [overflow-wrap:anywhere]" data-testid="subusage.session.tokens">
        {[
          ...TOKEN_PARTS.map((part) =>
            t('subusage.session.part', {
              name: t(`subusage.col.${part}`),
              value: formatTokens(tokenPart(use, part), locale),
            }),
          ),
          t('subusage.session.requests', { requests: formatNumber(use.requests, locale) }),
        ].join(' · ')}
      </span>
    </div>
  );
}

/** The sessions of one person as rows: the titles of their tasks are selected and loaded once for the list. */
export function useSessionItems(person: PersonUsage | null): readonly SessionItem[] {
  const { app } = useAppEnv();
  const { t } = useTexts();
  const sessions = person?.bySession ?? NO_SESSIONS;
  const targets = useMemo(() => titlesOf(sessions), [sessions]);
  const titles = useStore(
    useMemo(() => titlesSelector(targets), [targets]),
    app.store,
  );
  useEffect(() => {
    if (targets.length > 0) void titlesOfTasks(app.tasks, targets);
  }, [app, targets]);
  // a session's task is named by its key while work management is on (ADR-906 section 2; WM-06): the names and the
  // rows of its tasks, also of a task no list has loaded
  useWorkTasksOf(useMemo(() => targets.map((target) => ({ org: target.org_id, task: target.task_id })), [targets]));
  const user = person?.userId ?? '';
  return useMemo(
    () => sessions.map((use): SessionItem => ({ use, task: taskText(t, use, titles), user })),
    [sessions, user, titles, t],
  );
}

/** The latest sessions of one person, built only while their disclosure is open. */
function PersonSessions({ person, allTo }: { readonly person: PersonUsage; readonly allTo: string }) {
  const { t } = useTexts();
  // a hub before `by_session` lists more than the ten asked for
  const latest = useMemo(() => ({ ...person, bySession: person.bySession.slice(0, PREVIEW) }), [person]);
  const items = useSessionItems(latest);
  return (
    <div className="min-w-0" data-testid="subusage.sessions" data-user={person.userId}>
      <Overview total={person.sessions} allTo={allTo} testId="subusage.sessions.first">
        <OverviewList<SessionItem>
          items={items}
          getKey={sessionKey}
          Row={SessionRow}
          label={t('subusage.sessions')}
          rowAttributes={sessionAttributes}
          testId="subusage.sessions.rows"
        />
      </Overview>
    </div>
  );
}

/** The row of one person (module comment). */
export function PersonRow({ item }: RowProps<PersonItem>) {
  const { t, locale } = useTexts();
  const { person, name, sessionsTo } = item;
  return (
    <div className="flex min-w-0 flex-col">
      <div className="grid min-w-0 grid-cols-1 items-center gap-x-4 gap-y-1 py-1 md:grid-cols-[minmax(0,4fr)_minmax(0,2fr)_minmax(9rem,3fr)_minmax(0,3fr)]">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]" data-testid="subusage.person.name">
          {name}
        </span>
        <span className="tabular-nums" data-testid="subusage.tokens">
          {t('subusage.tokens', { tokens: formatTokens(person.tokens, locale) })}
        </span>
        <UsageBar
          share={person.tokenShare}
          label={t('subusage.person.share', { name })}
          testId="subusage.person.share"
        />
        <span className="min-w-0 text-sm text-gray-700">
          {t('subusage.col.estimated')}: <Estimated percent={person.estimatedPercent} testId="subusage.estimated" />
        </span>
      </div>
      <Disclosure summary={t('subusage.tokens.detail')} testId="subusage.person.detail">
        <TokenBreakdown figures={person} sessions={person.sessions} />
      </Disclosure>
      {person.bySession.length > 0 && (
        <Disclosure
          summary={t('subusage.sessions')}
          hint={formatNumber(person.sessions, locale)}
          testId="subusage.person.sessions"
        >
          <PersonSessions person={person} allTo={sessionsTo} />
        </Disclosure>
      )}
    </div>
  );
}
