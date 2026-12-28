// What the pages of "Who used how much" share (ADR-103; the landing page `/subscriptions/usage`, its full list and the
// page of one subscription, ADR-796): the period in the address (`?period=week`, a chosen span as `&from=&to=`; the
// default period leaves the address as it is), so a link and a reload lead to the same figures and the sub-pages keep
// the period of the page they were opened from; the hub's answer for it, read when shown and every `REFRESH_MS`; and
// the names of subscriptions and people (people by the names of the active organization, else of another
// organization of the user – a subscription of the workspace shows members of several, ADR-896 –, an agent as "Agent
// of …", oneself as "you"; every subscription by its e-mail address, never by its owner, owner order of 2026-12-23).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { readAddress, withAddress } from '../../core/calm/query';
import { requestErrorCode } from '../../core/requests/client';
import type { Selector } from '../../core/store';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import {
  loadUsage,
  type PersonOverall,
  type PersonSubscription,
  rangeOf,
  type SubscriptionUsage,
  type UsageAnswer,
  type UsagePeriod,
} from '../../core/subscriptions/usage';
import {
  type DayRange,
  DEFAULT_PERIOD,
  defaultRange,
  FROM_KEY,
  PERIOD_KEY,
  periodOf,
  periodQuery,
  TO_KEY,
} from '../../core/subscriptions/usage-view';
import { type Directory, selectDirectory } from '../../core/tasks/directory';
import { cachedSelector } from '../hooks/cachedSelector';
import { useStore } from '../hooks/useStore';
import { knownPersonName, personName } from '../names/names';
import { useAppEnv } from '../shell/context';
import { useRowAddresses } from './served';
import { useTexts } from './texts';
import { REFRESH_MS } from './useSubscriptions';

const KEYS = [PERIOD_KEY, FROM_KEY, TO_KEY] as const;

export interface UsagePeriodState {
  readonly period: UsagePeriod;
  /** The chosen span (the last seven days until the user chose one). */
  readonly range: DayRange;
  readonly setPeriod: (period: UsagePeriod) => void;
  readonly setRange: (range: DayRange) => void;
  /** The query that keeps this period on another page of "Who used how much" ('' for the default period). */
  readonly query: string;
}

/** The period of the page in its address (module comment). */
export function useUsagePeriod(): UsagePeriodState {
  const { search, hash } = useLocation();
  const navigate = useNavigate();
  const [proposed] = useState(() => defaultRange(Date.now()));
  const values = readAddress({ search, hash }, KEYS);
  const period = periodOf(values[PERIOD_KEY]!);
  const range: DayRange = { from: values[FROM_KEY] || proposed.from, to: values[TO_KEY] || proposed.to };
  // at once, not as a transition of the router: the address is the state of the period's controls (`useQuery.ts`)
  const write = (changes: Readonly<Record<string, string | null>>) =>
    void navigate(withAddress({ search, hash }, changes), { replace: true, flushSync: true });
  const setPeriod = (next: UsagePeriod) =>
    write({
      [PERIOD_KEY]: next === DEFAULT_PERIOD ? null : next,
      // a span belongs to the period "choose" only
      [FROM_KEY]: next === 'range' ? range.from : null,
      [TO_KEY]: next === 'range' ? range.to : null,
    });
  const setRange = (next: DayRange) => write({ [FROM_KEY]: next.from, [TO_KEY]: next.to });
  return { period, range, setPeriod, setRange, query: periodQuery(period, range) };
}

export interface UsageState {
  /** The answer for the period, null until it is read (and while another period's answer is the newest). */
  readonly answer: UsageAnswer | null;
  readonly error: string | null;
  /** The chosen span is no valid span: nothing is read. */
  readonly invalid: boolean;
  readonly reload: () => void;
}

/** The hub's answer for `period` (and `range` for a chosen span), of one `subscription` with the sessions of its
 *  people (at most `sessions` of each), or of the first `people` alone, read now and every `REFRESH_MS`; an answer that
 *  arrives after the period changed or the page was left is dropped. */
export function useUsage(
  period: UsagePeriod,
  range: DayRange,
  subscription?: string,
  sessions?: number,
  people?: number,
): UsageState {
  const { app } = useAppEnv();
  const [answer, setAnswer] = useState<{ key: string; value: UsageAnswer } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  const span = period === 'range' ? rangeOf(range.from, range.to) : null;
  const since = span?.since ?? null;
  const until = span?.until ?? null;
  const key = `${period}:${since ?? ''}:${until ?? ''}:${subscription ?? ''}:${sessions ?? ''}:${people ?? ''}`;
  const invalid = period === 'range' && span === null;
  useEffect(() => {
    if (invalid) return;
    let live = true;
    const read = () =>
      loadUsage(
        app.tasks,
        period,
        since === null || until === null ? undefined : { since, until },
        subscription,
        () => live,
        sessions,
        people,
      ).then(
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
  }, [app, period, since, until, subscription, sessions, people, key, invalid, round]);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  return { answer: answer !== null && answer.key === key ? answer.value : null, error, invalid, reload };
}

export interface UsageNames {
  /** The name of a subscription: its e-mail address (`title` of `texts.ts`); one of another owner (`shared`) has its ID
   *  behind the copy control as well. The address of its entry counts first, or in an answer that holds no entry (the
   *  first people alone) the one a person's subscription carries; then the row of the list. */
  readonly title: (usage: Pick<SubscriptionUsage, 'subscriptionId'>) => string;
  readonly shared: (usage: SubscriptionUsage) => boolean;
  /** Whether the pages show this subscription of a person, by the rule of `listed`: never by its ID for want of an
   *  address (ADR-1892 section 6e). */
  readonly known: (use: PersonSubscription) => boolean;
  /** The entries of the answer the pages show and count: one without an address is left out (ADR-1892 section 6e), one
   *  whose address only does not open here, or is not read yet, stays. */
  readonly listed: readonly SubscriptionUsage[];
  /** A person by the names of the active organization, oneself as "you"; one it does not name by the names of any
   *  other organization of the user (`nameOrgs`): a subscription of the workspace (ADR-896) shows every member of the
   *  user's organizations that may use it, the operator's pool those of several. */
  readonly person: (id: string) => string;
}

/** The organizations whose member lists name the people of the pages besides the active one: every organization the
 *  user's client knows (`known`) and every one a shared subscription of `rows` is usable through (its `use.orgs`),
 *  each once, by ID. */
export function nameOrgs(known: readonly string[], rows: readonly SubscriptionRow[]): string[] {
  const found = new Set(known);
  for (const row of rows) {
    if (row.source === 'shared' && row.use !== null && row.use !== 'own')
      for (const org of row.use.orgs) found.add(org);
  }
  return [...found].sort();
}

/** The member names of the organizations of `nameOrgs` (recomputed only when the organizations or the events
 *  changed). */
function directoriesSelector(rows: readonly SubscriptionRow[]): Selector<readonly Directory[]> {
  return cachedSelector(
    (state) => [state.orgs, state.events],
    (state) => nameOrgs(Object.keys(state.orgs.byId), rows).map((org) => selectDirectory(org)(state)),
  );
}

const NO_USAGE: readonly SubscriptionUsage[] = [];
const NO_PEOPLE: readonly PersonOverall[] = [];

/** The names of the pages (module comment), for the user's subscriptions `rows` and the entries of the hub's answer; for
 *  an answer without entries its `people`, whose subscriptions carry the addresses. */
export function useUsageNames(
  rows: readonly SubscriptionRow[],
  entries: readonly SubscriptionUsage[] = NO_USAGE,
  people: readonly PersonOverall[] = NO_PEOPLE,
): UsageNames {
  const { app } = useAppEnv();
  const { t, title, titleById } = useTexts();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(org ?? ''), app.store);
  // the address the answer carries of each subscription of another owner
  const carried = useMemo(
    () =>
      new Map(
        [...people.flatMap((person) => person.subscriptions), ...entries.filter((usage) => !usage.own)]
          .filter(({ address }) => address !== null)
          .map(({ subscriptionId, address }) => [subscriptionId, { subscriptionId, address }]),
      ),
    [entries, people],
  );
  const addressOf = useRowAddresses([...carried.values()]);
  const directories = useStore(
    useMemo(() => directoriesSelector(rows), [rows]),
    app.store,
  );
  return useMemo(() => {
    const byKey = new Map(rows.map((row) => [row.key, row]));
    // every subscription by its e-mail address (owner order of 2026-12-23, `title` of `texts.ts`), never by its owner's
    // or its label: one of another owner by the address the answer carries (ADR-1892 section 6e) and, until that is
    // opened, by the one its row of the list carries; an own one as the list titles it, one the list does not hold is
    // not shown
    const shared = (usage: SubscriptionUsage) => !usage.own && !usage.primary;
    const named = ({ subscriptionId }: Pick<SubscriptionUsage, 'subscriptionId'>): boolean =>
      byKey.has(subscriptionId) || carried.has(subscriptionId);
    return {
      shared,
      known: named,
      listed: entries.filter(named),
      title: ({ subscriptionId }) => {
        const row = byKey.get(subscriptionId);
        const found = carried.get(subscriptionId);
        const address = found === undefined ? null : addressOf(found);
        return address === null && row !== undefined ? title(row) : titleById(subscriptionId, address);
      },
      person: (id) => {
        if (id === me) return t('subusage.you');
        // the active organization's name first, then the first other organization of the user that names the person
        for (const known of [directory, ...directories]) {
          const name = knownPersonName(t, known, id);
          if (name !== undefined) return name;
        }
        return personName(t, directory, id);
      },
    };
  }, [rows, entries, carried, t, directory, directories, me, title, titleById, addressOf]);
}
