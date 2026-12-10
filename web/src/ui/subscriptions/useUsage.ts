// What the pages of "Who used how much" share (ADR-103; the landing page `/subscriptions/usage`, its full list and the
// page of one subscription, ADR-796): the period in the address (`?period=week`, a chosen span as `&from=&to=`; the
// default period leaves the address as it is), so a link and a reload lead to the same figures and the sub-pages keep
// the period of the page they were opened from; the hub's answer for it, read when shown and every `REFRESH_MS`; and
// the names of subscriptions and people (people by the names of the active organization, else of another
// organization of the user – a subscription of the workspace shows members of several, ADR-896 –, an agent as "Agent
// of …", oneself as "you"; another owner's further subscription never by its owner, ADR-703 section 6).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { readAddress, withAddress } from '../../core/calm/query';
import { requestErrorCode } from '../../core/requests/client';
import type { Selector } from '../../core/store';
import type { SubscriptionRow } from '../../core/subscriptions/subscriptions';
import {
  loadUsage,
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

/** The hub's answer for `period` (and `range` for a chosen span), read now and every `REFRESH_MS`; an answer that
 *  arrives after the period changed or the page was left is dropped. */
export function useUsage(period: UsagePeriod, range: DayRange): UsageState {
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

export interface UsageNames {
  /** The name of a subscription: its own name, "Subscription of <owner>" for another person's own one, and for a
   *  further subscription of another owner the sentence "Shared subscription" (`shared`: its ID tells several of them
   *  apart, behind the copy control). */
  readonly title: (usage: SubscriptionUsage) => string;
  readonly shared: (usage: SubscriptionUsage) => boolean;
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

/** The names of the pages (module comment), for the user's subscriptions `rows`. */
export function useUsageNames(rows: readonly SubscriptionRow[]): UsageNames {
  const { app } = useAppEnv();
  const { t, rowName } = useTexts();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(org ?? ''), app.store);
  const directories = useStore(
    useMemo(() => directoriesSelector(rows), [rows]),
    app.store,
  );
  return useMemo(() => {
    const byKey = new Map(rows.map((row) => [row.key, row]));
    // a further subscription of another owner is never named by its owner here (ADR-703 section 6; ADR-754 section 9:
    // only "My subscriptions" names the owner of an organization share), also one the list does not hold (no longer
    // shared); another person's own one is (ADR-103 section 3)
    const shared = (usage: SubscriptionUsage) => !usage.own && !usage.primary;
    return {
      shared,
      title: (usage) => {
        if (shared(usage)) return t('subscriptions.shared.name');
        const row = byKey.get(usage.subscriptionId);
        // a row of another owner's subscription names itself with its ID (`rowName`): no ID is shown here (ADR-796)
        if (row !== undefined && row.source !== 'shared') return rowName(row);
        return usage.own
          ? t('subscriptions.unnamed')
          : t('subusage.foreign', { name: personName(t, directory, usage.ownerId) });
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
    // `rowName` is a new function on every render; it is built from `t` and the owner names of a context these pages
    // do not provide (constant)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, t, directory, directories, me]);
}
