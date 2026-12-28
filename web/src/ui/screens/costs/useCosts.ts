// What the pages of the cost monitoring share (ADR-1010, 06-web.md section 9.3): the period in the address
// (`?period=&from=&to=&bucket=`, the default period leaves the address as it is), so a link and a reload lead to the
// same figures and the sub-pages keep the period of the page they were opened from; and the hub's answer for it, read
// on every visit and on every change of the period, then again as every page that reads once on mount
// (`useFreshReload`): as often as the credit badge reads the balance the real costs are charged from, when the page
// becomes visible again and after the live channel reconnects. An answer is held only by the page that shows it and
// only for the request it was read for: one that arrives after the period or order changed, after "Reload", after a
// newer one or after the page was left is dropped; nothing is kept between two visits (CONTRIBUTING.md "The frontend
// shows what the database holds").
//
// The order of the answers is safe by construction (`reduce`): every read of a page - its first page, an automatic
// re-read, "Reload", a further page - takes the next number of one counter of the page; a change of the request or
// "Reload" starts a new generation (the number of its first read). An answer or a failure is applied only when it is
// the newest of its kind in the current generation; a further page only while it is the one on its way. Every
// applied success clears the failure shown before it (a first page, a further page and a new generation alike).
import { useCallback, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { readAddress, withAddress } from '../../../core/calm/query';
import {
  type CostOverview,
  overviewTarget,
  type PersonView,
  personTarget,
  readOverview,
  readPerson,
} from '../../../core/costs/costs';
import { type CostPage, nextQuery, type PageRead } from '../../../core/costs/pages';
import {
  BUCKET_KEY,
  bucketOf,
  type CostBucket,
  type CostPeriod,
  type CostQuery,
  costQuery,
  type PeriodField,
  refusedField,
  DEFAULT_PERIOD,
  FROM_KEY,
  PERIOD_KEY,
  PERIOD_KEYS,
  periodOf,
  periodSearch,
  proposedSpan,
  TO_KEY,
} from '../../../core/costs/period';
import { localTimeZone } from '../../../core/i18n';
import { appendRows } from '../../../core/org/pages';
import { requestErrorCode } from '../../../core/requests/client';
import { useFreshReload } from '../../hooks/useFreshReload';
import { REFRESH_MS as CREDIT_REFRESH_MS } from '../../shell/header/billing';
import { useAppEnv } from '../../shell/context';

/** The fields of a chosen span (local date-time values). */
export interface FieldSpan {
  readonly from: string;
  readonly to: string;
}

export interface CostPeriodState {
  readonly period: CostPeriod;
  /** The bucket chosen in the address, null: the hub's default. */
  readonly bucket: CostBucket | null;
  /** The fields of a chosen span (the last seven days until the viewer chose one). */
  readonly span: FieldSpan;
  /** What the hub is asked for; null while the fields of a chosen span are no times. */
  readonly query: CostQuery | null;
  /** The query that keeps this period on another page of the cost monitoring ('' for the default period). */
  readonly search: string;
  readonly setPeriod: (period: CostPeriod) => void;
  readonly setBucket: (bucket: CostBucket) => void;
  readonly setSpan: (span: FieldSpan) => void;
}

/** The period of the page in its address (module comment). */
export function useCostPeriod(): CostPeriodState {
  const { search, hash } = useLocation();
  const navigate = useNavigate();
  const [proposed] = useState(() => proposedSpan(Date.now()));
  const values = readAddress({ search, hash }, PERIOD_KEYS);
  const period = periodOf(values[PERIOD_KEY]);
  const bucket = bucketOf(values[BUCKET_KEY]);
  const span: FieldSpan = { from: values[FROM_KEY] || proposed.from, to: values[TO_KEY] || proposed.to };
  const query = costQuery(
    { [PERIOD_KEY]: period, [FROM_KEY]: span.from, [TO_KEY]: span.to, [BUCKET_KEY]: bucket ?? '' },
    localTimeZone(),
  );
  // at once, not as a transition of the router: the address is the state of the period's controls (`calm/useQuery.ts`)
  const write = (changes: Readonly<Record<string, string | null>>) =>
    void navigate(withAddress({ search, hash }, changes), { replace: true, flushSync: true });
  return {
    period,
    bucket,
    span,
    query,
    search: periodSearch(values),
    setPeriod: (next) =>
      write({
        [PERIOD_KEY]: next === DEFAULT_PERIOD ? null : next,
        // a span belongs to the chosen span only; the bucket is chosen again for the new span
        [FROM_KEY]: next === 'range' ? span.from : null,
        [TO_KEY]: next === 'range' ? span.to : null,
        [BUCKET_KEY]: null,
      }),
    setBucket: (next) => write({ [BUCKET_KEY]: next }),
    setSpan: (next) => write({ [FROM_KEY]: next.from, [TO_KEY]: next.to }),
  };
}

export interface CostRead<T> {
  /** The answer for the period, null until the current request is read (the overview's "Reload" keeps it shown). */
  readonly answer: T | null;
  /** The code of the failed read of the period, null without one. */
  readonly error: string | null;
  /** The field of the period the hub refused (`400 request_invalid` with its pointer), null for any other failure. */
  readonly refused: PeriodField | null;
  readonly reload: () => void;
}

/** A failed read: its code and the field of the period the hub refused, if it names one. */
interface Failure {
  readonly code: string;
  readonly refused: PeriodField | null;
}

const failureOf = (failure: unknown): Failure => ({ code: requestErrorCode(failure), refused: refusedField(failure) });

/** The fields of a read for a failure of its request (none: no failure). */
const failed = (failure: Failure | null): Pick<CostRead<unknown>, 'error' | 'refused'> => ({
  error: failure?.code ?? null,
  refused: failure?.refused ?? null,
});

/** What a page holds of its reads: one generation, the reads of one request since its start or its last "Reload". */
interface Reads<T> {
  /** The request of the generation, null while none is asked. */
  readonly target: string | null;
  /** The number of the generation's first read. */
  readonly generation: number;
  /** The number of the newest first-page read applied in the generation (0: none yet). */
  readonly applied: number;
  /** The number of the newest further page asked for in the generation (0: none). */
  readonly asked: number;
  /** The number of the further page on its way, null while none is. */
  readonly busy: number | null;
  /** Whether the page holds further pages the viewer asked for. */
  readonly paged: boolean;
  readonly value: T | null;
  readonly error: Failure | null;
}

/** An answer of the hub, or the failure of its read. */
type Result<T> = { readonly value: T } | { readonly failure: Failure };

type Action<T> =
  /** A new generation for `target`; `keep`: the value of the same request stays shown until the new one is read. */
  | { readonly kind: 'start'; readonly generation: number; readonly target: string | null; readonly keep: boolean }
  /** The first page read `n` of `generation` (the first read of it, an automatic re-read). */
  | { readonly kind: 'first'; readonly generation: number; readonly n: number; readonly result: Result<T> }
  /** The end of the list: the further page `n` is asked for. */
  | { readonly kind: 'ask'; readonly n: number }
  /** The further page `n`, as the change of the pages it brings. */
  | { readonly kind: 'more'; readonly n: number; readonly result: Result<(pages: T) => T> };

const NOTHING: Reads<never> = {
  target: null,
  generation: 0,
  applied: 0,
  asked: 0,
  busy: null,
  paged: false,
  value: null,
  error: null,
};

/** The one place where an answer meets the page (module comment). */
function reduce<T>(state: Reads<T>, action: Action<T>): Reads<T> {
  switch (action.kind) {
    case 'start': {
      const kept = action.keep && action.target === state.target;
      return {
        ...NOTHING,
        target: action.target,
        generation: action.generation,
        // the pages kept are read again as they are shown: the list still holds further pages
        paged: kept && state.paged,
        value: kept ? state.value : null,
      };
    }
    case 'first':
      // only the newest read of the current generation that is newer than the viewer's last further page (an older one
      // would replace the list the viewer asked to extend)
      if (action.generation !== state.generation || action.n <= state.applied || action.n <= state.asked) return state;
      return 'value' in action.result
        ? { ...state, applied: action.n, value: action.result.value, error: null }
        : { ...state, applied: action.n, error: action.result.failure };
    case 'ask':
      return { ...state, asked: action.n, busy: action.n };
    case 'more':
      // only the further page on its way: a new generation ends it, and while it is on its way the list does not change
      // (no first page is applied or read), so it continues the cursor it was asked for
      if (action.n !== state.busy) return state;
      // every success clears the failure it supersedes: a further page that arrives ends the failure of a former
      // further page and that of an earlier first-page read alike, as the list now holds current data of the hub
      return 'value' in action.result
        ? // a further page is asked for only once the first page was read
          { ...state, busy: null, paged: true, value: action.result.value(state.value!), error: null }
        : { ...state, busy: null, error: action.result.failure };
  }
}

type Context = Parameters<typeof readPerson>[0];

/** The request context of the session, the same object across renders: the session's `tasks` is a getter that builds
 *  a new object on every access (`core/account/session.ts`), and `useReads` starts a new generation whenever its
 *  context changes - with a new context on every render each start would render again, without end. */
export function useTasksContext(): Context {
  const { app } = useAppEnv();
  return useMemo(() => app.tasks, [app]);
}

/** The reads of one page (module comment): their state, and the first page read on every start of a generation (a
 *  visit, a change of the request, "Reload" - a new `round`), then again on each call of the returned `again` while the
 *  page shows that request. The generation starts before the page is painted: no figure of the former request is
 *  shown with the new one. `keep`: the value of the same request stays shown until the new one is read. */
export function useReads<T>(
  context: Context,
  target: string | null,
  round: number,
  keep: boolean,
  read: (context: Context, target: string) => Promise<T>,
) {
  const [state, dispatch] = useReducer(reduce<T>, NOTHING);
  // the one counter of the page's reads
  const counter = useRef(0);
  const again = useRef<(() => void) | null>(null);
  useLayoutEffect(() => {
    const generation = (counter.current += 1);
    dispatch({ kind: 'start', generation, target, keep });
    if (target === null) return;
    const first = (n: number) =>
      void read(context, target).then(
        (value) => dispatch({ kind: 'first', generation, n, result: { value } }),
        (failure: unknown) => dispatch({ kind: 'first', generation, n, result: { failure: failureOf(failure) } }),
      );
    first(generation);
    again.current = () => first((counter.current += 1));
    return () => {
      again.current = null;
    };
  }, [context, target, round, keep, read]);
  return { state, dispatch, number: () => (counter.current += 1), again: () => again.current?.() };
}

/** The whole answer at `target`, read again by itself (module comment). "Reload" keeps the figures of the same request
 *  shown until the new ones are read. */
function useAnswer<T>(target: string | null, read: (context: Context, target: string) => Promise<T>): CostRead<T> {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const { state, again } = useReads(useTasksContext(), target, round, true, read);
  useFreshReload(app.store, again, CREDIT_REFRESH_MS);
  return { answer: state.value, ...failed(state.error), reload: () => setRound((old) => old + 1) };
}

/** The overview of `org` for `query` with the first `limit` rows of each list. */
export const useCostOverview = (org: string, query: CostQuery | null, limit: number): CostRead<CostOverview> =>
  useAnswer(query === null ? null : overviewTarget(org, query, limit), readOverview);

/** One person's figures for `query` with the first `limit` tasks and models. */
export const useCostPerson = (
  org: string,
  user: string,
  query: CostQuery | null,
  limit: number,
): CostRead<PersonView> => useAnswer(query === null ? null : personTarget(org, user, query, limit), readPerson);

export interface ListRead<T> extends CostRead<CostPage<T>> {
  /** The rows of every page read so far, in the hub's order. */
  readonly rows: readonly T[];
  /** Whether the hub has a further page. */
  readonly hasMore: boolean;
  readonly loadingMore: boolean;
  readonly loadMore: () => void;
}

interface Pages<T> {
  readonly first: CostPage<T>;
  readonly rows: readonly T[];
  readonly next: string | null;
  /** How many pages of the hub the rows came from. */
  readonly pages: number;
}

/** `old` with the page after it. */
const withPage = <T>(old: Pages<T>, page: CostPage<T>, key: (row: T) => string): Pages<T> => ({
  ...old,
  rows: appendRows(old.rows, page.rows, key),
  next: page.next,
  pages: old.pages + 1,
});

const NO_ROWS: readonly never[] = [];

/** A full list for `query`: the first page read as the overview is, further pages as the list is scrolled (with the
 *  hub's cursor, over the span the first page summed). While a further page is on its way or more than the first page is
 *  shown the list is not read again by itself (that would drop the pages the viewer asked for); a change of the request
 *  starts at the first page, and so does "Reload" without `keep`. `targetOf`: the request of the page after a cursor;
 *  `read` and `key` are stable. `keep`: "Reload" reads as many pages again as are shown and keeps the rows shown until
 *  they are read, so the viewer keeps the place in the list. */
export function useCostList<T>(
  query: CostQuery | null,
  targetOf: (query: CostQuery, before: string | null) => string,
  read: PageRead<T>,
  key: (row: T) => string,
  keep = false,
): ListRead<T> {
  const { app } = useAppEnv();
  const target = query === null ? null : targetOf(query, null);
  const [round, setRound] = useState(0);
  // the request of the newest render, set before the effect of `useReads` reads it
  const request = useRef({ query, targetOf });
  useLayoutEffect(() => {
    request.current = { query, targetOf };
  });
  // the pages shown for a request: what "Reload" reads again
  const loaded = useRef<{ readonly target: string | null; readonly pages: number }>({ target: null, pages: 1 });
  const readFirst = useCallback(
    async (context: Context, first: string): Promise<Pages<T>> => {
      const asked = request.current;
      const wanted = loaded.current.target === first ? loaded.current.pages : 1;
      const page = await read(context, first);
      let list: Pages<T> = { first: page, rows: page.rows, next: page.next, pages: 1 };
      while (list.pages < wanted && list.next !== null) {
        list = withPage(list, await read(context, asked.targetOf(nextQuery(asked.query!, page), list.next)), key);
      }
      return list;
    },
    [read, key],
  );
  const { state, dispatch, number, again } = useReads(useTasksContext(), target, round, keep, readFirst);
  useLayoutEffect(() => {
    loaded.current = { target: state.target, pages: keep ? (state.value?.pages ?? 1) : 1 };
  }, [state.target, state.value, keep]);
  useFreshReload(
    app.store,
    () => {
      // a further page on its way or shown: reading the first page again would drop the pages the viewer asked for
      if (state.busy === null && !state.paged) again();
    },
    CREDIT_REFRESH_MS,
  );
  const shown = state.value;
  // a further page is asked for only while the hub names one of the period read (`hasMore`): `query` and the rows are
  // set then
  const loadMore = () => {
    const n = number();
    dispatch({ kind: 'ask', n });
    void read(app.tasks, targetOf(nextQuery(query!, shown!.first), shown!.next)).then(
      (page) => dispatch({ kind: 'more', n, result: { value: (old) => withPage(old, page, key) } }),
      (failure: unknown) => dispatch({ kind: 'more', n, result: { failure: failureOf(failure) } }),
    );
  };
  return {
    answer: shown?.first ?? null,
    rows: shown?.rows ?? NO_ROWS,
    hasMore: shown !== null && shown.next !== null,
    // rows kept over a "Reload" are not continued: the pages on their way replace them
    loadingMore: state.busy !== null || (shown !== null && state.applied === 0),
    loadMore,
    ...failed(state.error),
    reload: () => setRound((old) => old + 1),
  };
}
