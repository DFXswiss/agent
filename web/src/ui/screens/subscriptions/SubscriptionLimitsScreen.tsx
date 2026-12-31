// The page "Refusals and limits" of one own subscription (SUB-LIMITS; calm pages ADR-796):
// `/subscriptions/limits/:subscription`, a sub-page of "My subscriptions" reached from the subscription on its full
// list. Every limit the hub made of the subscription, the newest or the oldest first as the hub orders them
// (`useHubView`), in the shared sub-page shell:
// what it was (refused, used up, held back, model not in the plan, refused by the device) and when, the answer that
// made it (the status; the provider's own text is not stored), the model, the record version and the reason where there
// is one, until when, what ended it and when, and the session with its task (a link where the user reads its workgroup)
// and the device. Everything is the hub's answer (`core/subscriptions/limits.ts`), read when the page opens, 50 limits
// at a time as the list is scrolled; the page computes no state. Search and the filters kind and state live in the
// address.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import '../../../core/i18n/lazy/sublimits';
import { requestErrorCode } from '../../../core/requests/client';
import { type Limit, LIMIT_KINDS, type LimitKind, loadLimits } from '../../../core/subscriptions/limits';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { NameWithId } from '../../calm/NameWithId';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { type AskedView, useHubView } from '../../calm/useHubView';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import type { RowProps } from '../../lists/WindowedList';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { TICK_MS, useTexts } from '../../subscriptions/texts';
import { useSubscriptions } from '../../subscriptions/useSubscriptions';

/** The tone of a kind: a refusal is bad, a limit that passes by itself waits. */
const KIND_TONE: Readonly<Record<LimitKind, Tone>> = {
  blocked: 'bad',
  exhausted: 'bad',
  deferred: 'warn',
  refused_model: 'warn',
  runner_refused: 'neutral',
};

/** One row: a limit and the clock of the page. */
interface LimitItem {
  readonly limit: Limit;
  readonly now: number;
}

const limitKey = (item: LimitItem): string => item.limit.id;

/** The most rows the list renders: four of its pages of 25. A limit is a heavy row of four lines (kind, time and answer;
 *  model, version and reason; its end; session, task and device with their copy controls), so the list sets its window
 *  from that weight, below the 200 of a table (ADR-086 section 1, "Weight, not only rows"; 06-web.md: heavy rows
 *  fewer): 175 rows measured 6 662 elements, over the page budget of 6 000 (KOR-35). */
export const LIMITS_MAX_ROWS = 100;
const limitAttributes = (item: LimitItem) => ({
  'data-testid': 'sublimits.limit',
  'data-kind': item.limit.kind,
  'data-ended': item.limit.end === null ? 'no' : 'yes',
});

const FACT = 'min-w-0 text-gray-700 [overflow-wrap:anywhere]';

/** The answer that made a limit, in words. */
function statusText(t: ReturnType<typeof useTexts>['t'], limit: Limit): string {
  if (limit.status === null) return t('sublimits.status.none');
  if (limit.status === 'model_not_in_plan') return t('sublimits.status.model_not_in_plan');
  return t('sublimits.status', { status: limit.status });
}

/** The reasons a limit may name: a provider's wait (`agent_hub.models.limits.RETRY_AFTER`) and the runner's reasons of
 *  `access_refused` (`contracts/outbox/objects.json#/$defs/body_access_refused`). */
const REASONS: readonly string[] = [
  'retry_after',
  'not_released',
  'sealed_use',
  'record_invalid',
  'token_expired',
  'unreadable',
  'missing',
  'order_invalid',
  'model_not_served',
  'logs_read',
];

/** The reason of a limit in words; one this page does not know is said as such, never as the hub's code. */
function reasonText(t: ReturnType<typeof useTexts>['t'], reason: string): string {
  return t('sublimits.reason', {
    reason: t(REASONS.includes(reason) ? `sublimits.reason.${reason}` : 'sublimits.reason.other'),
  });
}

/** What ended a limit, in words (the hub names it). */
function endText(t: ReturnType<typeof useTexts>['t'], limit: Limit): string {
  const end = limit.end;
  if (end === null) return t('sublimits.end.holds');
  if (end.cause === 'version' && end.at === null) return t('sublimits.end.version.untimed');
  return t(`sublimits.end.${end.cause}`);
}

function LimitRow({ item }: RowProps<LimitItem>) {
  const { t } = useTexts();
  const { limit, now } = item;
  const facts = [
    ...(limit.model === null ? [] : [t('sublimits.model', { model: limit.model })]),
    ...(limit.identity === null ? [] : [t('sublimits.version', { version: limit.identity })]),
    ...(limit.reason === null ? [] : [reasonText(t, limit.reason)]),
  ];
  return (
    <div className="flex min-w-0 flex-col gap-0.5 text-sm">
      <span className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <StateLabel
          label={t(`sublimits.kind.${limit.kind}`)}
          tone={KIND_TONE[limit.kind]}
          code={limit.kind}
          testId="sublimits.kind"
        />
        <TimeLabel at={limit.at} now={now} testId="sublimits.at" />
        <span className={FACT} data-testid="sublimits.status">
          {statusText(t, limit)}
        </span>
      </span>
      {facts.length > 0 && (
        <span className={FACT} data-testid="sublimits.facts">
          {facts.join(' · ')}
        </span>
      )}
      <span className="flex min-w-0 flex-wrap items-center gap-x-2" data-testid="sublimits.end">
        <span className={limit.end === null ? 'font-semibold text-red-800' : 'text-gray-700'}>{endText(t, limit)}</span>
        {limit.end?.at != null && <TimeLabel at={limit.end.at} variant="exact" now={now} testId="sublimits.end.at" />}
        {limit.end === null && limit.until !== null && (
          <span className="text-gray-700">
            {t('sublimits.until')} <TimeLabel at={limit.until} variant="until" now={now} testId="sublimits.until" />
          </span>
        )}
      </span>
      <span className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-gray-700">
        {limit.sessionId !== null && (
          <NameWithId name={t('sublimits.session')} id={limit.sessionId} testId="sublimits.session" />
        )}
        <TaskPart limit={limit} />
        {limit.deviceId !== null && (
          <NameWithId name={t('sublimits.device')} id={limit.deviceId} testId="sublimits.device" />
        )}
      </span>
    </div>
  );
}

/** The task of the limit's session: a link where the user reads its workgroup, else what the user may know of it. */
function TaskPart({ limit }: { readonly limit: Limit }) {
  const { t } = useTexts();
  if (limit.taskId === null) return <span data-testid="sublimits.task.none">{t('sublimits.task.none')}</span>;
  if (!limit.readable || limit.orgId === null)
    return <NameWithId name={t('sublimits.task.unreadable')} id={limit.taskId} testId="sublimits.task.unreadable" />;
  return (
    <NameWithId name={t('sublimits.task.open')} id={limit.taskId} testId="sublimits.task">
      <Link
        to={`/o/${encodeURIComponent(limit.orgId)}/t/${encodeURIComponent(limit.taskId)}`}
        className="inline-flex min-h-11 items-center text-blue-800 underline"
        data-testid="sublimits.task.link"
      >
        {t('sublimits.task.open')}
      </Link>
    </NameWithId>
  );
}

interface LimitsState {
  /** The loaded limits in the hub's order; null until the first page is read. */
  readonly limits: readonly Limit[] | null;
  readonly hasMore: boolean;
  readonly loading: boolean;
  readonly error: string | null;
  readonly loadMore: () => void;
  readonly reload: () => void;
}

/** The limits of the subscription `id`: the first page when the page opens (and again on "Reload"), the next ones as
 *  the list is scrolled. The page mounts this anew for every subscription it shows (`key` of `Limits`), so one mount
 *  reads one subscription; within it every read has a number that only grows ("Reload" and another order start the next
 *  one), and every answer - a page or a failure - of a read that is no longer current is dropped and changes nothing. */
function useLimits(id: string, { view, took }: AskedView): LimitsState {
  const { app } = useAppEnv();
  // the number of the current read: it only grows, so a read's number never comes back within one mount
  const [read, setRead] = useState(0);
  const [asked, setAsked] = useState(view);
  if (asked !== view) {
    setAsked(view);
    setRead(read + 1);
  }
  const currentRead = useRef(read);
  useLayoutEffect(() => {
    currentRead.current = read;
  }, [read]);
  const [found, setFound] = useState<{
    readonly read: number;
    readonly limits: readonly Limit[];
    readonly next: string | null;
  } | null>(null);
  const [error, setError] = useState<{ readonly read: number; readonly code: string } | null>(null);
  // the read whose further page loads
  const [loadingRead, setLoadingRead] = useState<number | null>(null);
  useEffect(() => {
    let live = true;
    loadLimits(app.tasks, id, null, view).then(
      (page) => live && setFound({ read, limits: took(page).limits, next: page.nextCursor }),
      (failure: unknown) => live && setError({ read, code: requestErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, id, read, view, took]);
  const current = found !== null && found.read === read ? found : null;
  const next = current?.next ?? null;
  // called by the end of the list only, while the hub has a further page and none loads; a
  // page that arrives clears the failure of an earlier one; an answer of a read that is no longer current is
  // dropped, a failure as much as a page
  const loadMore = useCallback(() => {
    setLoadingRead(read);
    loadLimits(app.tasks, id, next, view).then(
      (page) => {
        if (currentRead.current !== read) return;
        const further = took(page).limits;
        // a further page is asked for only once a page of this read is there
        setFound((before) => ({ read, limits: [...before!.limits, ...further], next: page.nextCursor }));
        setError(null);
        setLoadingRead(null);
      },
      (failure: unknown) => {
        if (currentRead.current !== read) return;
        setError({ read, code: requestErrorCode(failure) });
        setLoadingRead(null);
      },
    );
  }, [app, id, read, next, view, took]);
  const reload = useCallback(() => setRead((value) => value + 1), []);
  return {
    limits: current?.limits ?? null,
    hasMore: next !== null,
    loading: loadingRead === read,
    error: error !== null && error.read === read ? error.code : null,
    loadMore,
    reload,
  };
}

/** The state of the first read: loading, or a failure with "Reload". */
function LimitsStatus({ state }: { readonly state: LimitsState }) {
  const { t } = useTexts();
  const reason = useReason();
  if (state.error !== null)
    return (
      <p role="alert" data-testid="sublimits.load-failed" data-code={state.error}>
        {t('sublimits.load-failed', { reason: reason(state.error) })}{' '}
        <button type="button" className="min-h-11 underline" onClick={state.reload} data-testid="sublimits.reload">
          {t('sublimits.reload')}
        </button>
      </p>
    );
  return <p data-testid="sublimits.loading">{t('sublimits.loading')}</p>;
}

const matchesLimit = (item: LimitItem, values: Readonly<Record<string, string>>): boolean =>
  (values.kind === '' || values.kind === item.limit.kind) &&
  (values.state === '' || (values.state === 'holds') === (item.limit.end === null));

function Limits({ id }: { readonly id: string }) {
  const { t, fullName } = useTexts();
  const hub = useHubView<LimitItem>();
  const state = useLimits(id, hub);
  const subs = useSubscriptions();
  const now = useNow(true, TICK_MS);
  const row = subs.rows?.find((found) => found.key === id) ?? null;
  const items = useMemo(() => (state.limits ?? []).map((limit): LimitItem => ({ limit, now })), [state.limits, now]);
  const text = useCallback(
    (item: LimitItem) =>
      [
        t(`sublimits.kind.${item.limit.kind}`),
        statusText(t, item.limit),
        item.limit.model ?? '',
        endText(t, item.limit),
      ].join(' '),
    [t],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: 'kind',
        label: t('sublimits.filter.kind'),
        options: LIMIT_KINDS.map((value) => ({ value, label: t(`sublimits.kind.${value}`) })),
      },
      {
        key: 'state',
        label: t('sublimits.filter.state'),
        options: ['holds', 'ended'].map((value) => ({ value, label: t(`sublimits.filter.state.${value}`) })),
      },
    ],
    [t],
  );
  return (
    <FullListPage<LimitItem>
      title={row === null ? t('sublimits.title') : `${t('sublimits.title')}: ${fullName(row)}`}
      info={
        <Info topic={t('sublimits.title')} testId="sublimits.info">
          {t('sublimits.intro')}
        </Info>
      }
      back={{ to: '/subscriptions/all', label: t('sublimits.back') }}
      listId="subscriptions.limits"
      items={items}
      getKey={limitKey}
      Row={LimitRow}
      rowAttributes={limitAttributes}
      text={text}
      searchLabel={t('sublimits.search')}
      localSearch
      filters={filters}
      matches={matchesLimit}
      {...(hub.controls.sorts !== undefined && { sorts: hub.controls.sorts })}
      sortStays
      ready={state.limits !== null}
      maxRows={LIMITS_MAX_ROWS}
      hasMore={state.hasMore}
      loading={state.loading}
      failed={state.error !== null}
      onLoadMore={state.loadMore}
      {...(state.limits !== null && {
        intro: (
          <>
            <p className="text-sm text-gray-700" data-testid="sublimits.left-out">
              {t('sublimits.left-out')}
            </p>
            {/* a further page that could not be read: the loaded limits stay, "Reload" reads them all again */}
            {state.error !== null && <LimitsStatus state={state} />}
          </>
        ),
      })}
      empty={
        state.limits === null ? (
          <LimitsStatus state={state} />
        ) : (
          <p className="text-gray-700" data-testid="sublimits.empty">
            {t('sublimits.empty')}
          </p>
        )
      }
      testId="sublimits.page"
    />
  );
}

export function SubscriptionLimitsScreen() {
  const { app } = useAppEnv();
  const location = useLocation();
  // the route names the subscription
  const { subscription } = useParams() as { subscription: string };
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search, location.hash)} replace />;
  // a page of its own for every subscription: opening another one drops everything of the one before
  return <Limits key={subscription} id={subscription} />;
}
