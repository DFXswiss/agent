// What the pages of the cost monitoring share (ADR-1010, 06-web.md section 9.3): the period in the address
// (`?period=&from=&to=&bucket=`, the default period leaves the address as it is), so a link and a reload lead to the
// same figures and the sub-pages keep the period of the page they were opened from; and the hub's answer for it, read
// on every visit and on every change of the period, then again as every page that reads once on mount
// (`useFreshReload`): as often as the credit badge reads the balance the real costs are charged from, when the page
// becomes visible again and after the live channel reconnects. An answer is held only by the page that shows it and
// only for the request it was read for: one that arrives after the period changed or the page was left is dropped;
// nothing is kept between two visits (CONTRIBUTING.md "The frontend shows what the database holds").
import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { readAddress, withAddress } from '../../../core/calm/query';
import {
  type CostOverview,
  type OverviewScope,
  overviewTarget,
  type ModelSort,
  type PeopleSort,
  type TaskSort,
  type PersonTask,
  type PersonView,
  personTarget,
  readOverview,
  readPerson,
} from '../../../core/costs/costs';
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
  /** The answer for the period, null until it is read (and while another period's answer is the newest). */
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

/** A value of the request `key` (an answer, or the code of a failed read). */
interface Keyed<T> {
  readonly key: string;
  readonly value: T;
}

const ofKey = <T>(found: Keyed<T> | null, key: string | null): T | null =>
  found !== null && found.key === key ? found.value : null;

/** The overview of `org` for `query` (`scope`: the first rows of each list, every person or every task). */
export function useCostOverview(
  org: string,
  query: CostQuery | null,
  scope: OverviewScope,
  sort: PeopleSort | TaskSort | ModelSort | null = null,
): CostRead<CostOverview> {
  const { app } = useAppEnv();
  // the request is the key of everything read for it (the period and the hub's order of the list)
  const target = query === null ? null : overviewTarget(org, query, scope, sort);
  const [found, setFound] = useState<Keyed<CostOverview> | null>(null);
  const [error, setError] = useState<Keyed<Failure> | null>(null);
  const [round, setRound] = useState(0);
  // the read of the current request, for `useFreshReload`; none while no request is asked or after the page was left
  const again = useRef<(() => void) | null>(null);
  useEffect(() => {
    if (target === null) return;
    let live = true;
    const read = () =>
      void readOverview(app.tasks, target).then(
        (value) => {
          if (!live) return;
          setFound({ key: target, value });
          setError(null);
        },
        (failure: unknown) => live && setError({ key: target, value: failureOf(failure) }),
      );
    read();
    again.current = read;
    return () => {
      live = false;
      again.current = null;
    };
  }, [app, target, round]);
  useFreshReload(app.store, () => again.current?.(), CREDIT_REFRESH_MS);
  const reload = () => {
    setError(null);
    setRound(round + 1);
  };
  return { answer: ofKey(found, target), ...failed(ofKey(error, target)), reload };
}

export interface PersonRead extends CostRead<PersonView> {
  /** The person's tasks of every page read so far, in the hub's order. */
  readonly tasks: readonly PersonTask[];
  /** Whether the hub has a further page. */
  readonly hasMore: boolean;
  readonly loadingMore: boolean;
  readonly loadMore: () => void;
}

interface Pages {
  readonly first: PersonView;
  readonly tasks: readonly PersonTask[];
  readonly next: string | null;
}

/** Reads the first page of a person at `target` into `setPages` (its failure into `setError`) while `live`. */
function readFirst(
  context: Parameters<typeof readPerson>[0],
  target: string,
  live: () => boolean,
  setPages: (pages: Keyed<Pages>) => void,
  setError: (error: Keyed<Failure> | null) => void,
): void {
  void readPerson(context, target).then(
    (value) => {
      if (!live()) return;
      setPages({ key: target, value: { first: value, tasks: value.tasks, next: value.next } });
      setError(null);
    },
    (failure: unknown) => live() && setError({ key: target, value: failureOf(failure) }),
  );
}

/** One person's figures and tasks for `query`: the first page read as the overview is, further pages on request
 *  ("Load more" with the hub's cursor). While more than the first page is shown the page is not read again by itself
 *  (that would drop the pages the viewer asked for); a change of the period or "Reload" starts at the first page.
 *  `modelsSort`: the hub's order of the person's models (the full list of the person's models). */
export function useCostPerson(
  org: string,
  user: string,
  query: CostQuery | null,
  sort: TaskSort | null = null,
  modelsSort: ModelSort | null = null,
): PersonRead {
  const { app } = useAppEnv();
  const target = query === null ? null : personTarget(org, user, query, null, sort, modelsSort);
  const [pages, setPages] = useState<Keyed<Pages> | null>(null);
  const [error, setError] = useState<Keyed<Failure> | null>(null);
  // the further page on its way: its request and the round of the first page it was asked for (`epoch`)
  const [busy, setBusy] = useState<Keyed<object> | null>(null);
  const [round, setRound] = useState(0);
  // a request and its "Reload": what a further page and its busy state belong to
  const epoch = target === null ? null : `${round} ${target}`;
  const current = ofKey(pages, target);
  const paged = current !== null && current.tasks.length > current.first.tasks.length;
  // the read of the first page of the current request, for `useFreshReload`; none after the page was left
  const again = useRef<(() => void) | null>(null);
  // whether the first page's read of `epoch` is still the current one (false after a change of the period, "Reload"
  // or leaving the page), for a further page that answers late
  const alive = useRef<(() => boolean) | null>(null);
  // the first page: on every visit, change of the period and "Reload", then as `useFreshReload` says while it is the
  // only one
  useEffect(() => {
    if (target === null) return;
    let live = true;
    const read = () => readFirst(app.tasks, target, () => live, setPages, setError);
    read();
    again.current = read;
    alive.current = () => live;
    return () => {
      live = false;
      again.current = null;
    };
  }, [app, target, round]);
  useFreshReload(
    app.store,
    () => {
      // more than the first page shown: reading the first page again would drop the pages the viewer asked for
      if (!paged) again.current?.();
    },
    CREDIT_REFRESH_MS,
  );
  const before = current?.next ?? null;
  // the next page in the same order: a cursor belongs to the order it was read in
  const more = query === null || before === null ? null : personTarget(org, user, query, before, sort, modelsSort);
  // "Load more" is offered only while the hub names a further page of the period read (`hasMore`): `more` and the
  // period's `target` are set then
  const loadMore = () => {
    const key = target!;
    // "Load more" is offered only once the first page was read: its read set `alive`
    const live = alive.current!;
    const request = {};
    setBusy({ key: epoch!, value: request });
    // the busy state ends with its own request only: a later "Load more" keeps its own
    const done = () => setBusy((old) => (old?.value === request ? null : old));
    void readPerson(app.tasks, more!).then(
      (value) => {
        // a page of another period, or one whose place was already filled, is dropped
        setPages((old) =>
          old === null || old.key !== key || old.value.next !== before
            ? old
            : { key, value: { ...old.value, tasks: [...old.value.tasks, ...value.tasks], next: value.next } },
        );
        done();
      },
      (failure: unknown) => {
        // a failure after a change of the period or "Reload" neither shows over the new first page nor replaces the
        // failure of the current request
        if (live()) setError({ key, value: failureOf(failure) });
        done();
      },
    );
  };
  const reload = () => {
    setError(null);
    setPages(null);
    setRound(round + 1);
  };
  return {
    answer: current?.first ?? null,
    tasks: current?.tasks ?? [],
    hasMore: before !== null,
    loadingMore: ofKey(busy, epoch) !== null,
    loadMore,
    ...failed(ofKey(error, target)),
    reload,
  };
}
