// The reads of the automation pages (ADR-906 section 8; work package WM-15a). The rules and their sealed names are read
// at every visit and after every write through `useConfigPage` of WM-19a (the hub's rows and the names of `rule.profile`
// read to the start, side by side; the rows of an earlier read stay while a new one runs). Two reads of their own:
//
// - the archived rules of a full list after its first page (`useMoreRules`), and
// - the runs of a rule on the tasks of one workgroup (`useRuns`), whose workgroup the page lets the reader choose.
//
// Every read is guarded per request: an answer that comes after the page moved on - another organization, rule, topic or
// workgroup, a newer read of the list - is dropped, so a late answer never overwrites a newer one. A page keys its body
// by the identity it shows (the organization, the topic, the rule), so its state starts afresh when that identity
// changes.
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { AppSession } from '../../../core/account/session';
import { requestErrorCode } from '../../../core/requests/client';
import { readableWorkgroups } from '../../../core/tasks/overview';
import {
  type Paged,
  readRuns,
  readRulesPage,
  type Rule,
  RULE_KIND,
  type RuleProfile,
  ruleProfiles,
  type Run,
} from '../../../core/work/automation';
import { loadResolutionNames, loadWorkNames } from '../../../core/work/names';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import { type ConfigPage, useConfigPage } from '../work-config/hooks';

/** The rules of a list: the live ones and the first page of the archived ones (a full list), or the live ones alone. */
export interface RulesRead {
  readonly live: readonly Rule[];
  readonly archived: Paged<Rule> | null;
}

/** The read of a list of rules (module comment): `topic` names the topic whose rules and the organization's are read,
 *  `archived` adds the first page of the archived ones. */
export function useRulesRead(org: string, topic: string | undefined, archived: boolean): ConfigPage<RulesRead> {
  return useConfigPage(org, RULE_KIND, async (app: AppSession): Promise<RulesRead> => {
    const query = topic === undefined ? {} : { topic };
    const [live, old] = await Promise.all([
      readRulesPage(app.tasks, org, query),
      archived ? readRulesPage(app.tasks, org, { ...query, archived: true }) : Promise.resolve(null),
    ]);
    return { live: live.items, archived: old };
  });
}

/** The profiles of `rules`: the organization's events selected and the profiles computed for the whole list. */
export function useRuleProfiles(org: string, rules: readonly Rule[]): ReadonlyMap<string, RuleProfile> {
  const { app } = useAppEnv();
  const scope = useStore((state) => state.events[org], app.store);
  const key = rules.map((rule) => rule.id).join(' ');
  return useMemo(() => ruleProfiles(scope, key === '' ? [] : key.split(' ')), [key, scope]);
}

/** Pages read after a first one: the items, the next position, and the state of the read that is on its way. */
interface More<T> {
  /** The first page these follow (the page's read); another first page starts them afresh. */
  readonly from: unknown;
  readonly items: readonly T[];
  readonly next: string | null;
  /** `null` while no read is on its way and the last one did not fail; `loading`; or the failure's code. */
  readonly read: null | 'loading' | { readonly code: string };
}

/** The archived rules after the first page of a full list (`first`): "Load more" reads the next page. */
export function useMoreRules(org: string, topic: string | undefined, first: Paged<Rule> | null) {
  const { app } = useAppEnv();
  const [state, setState] = useState<More<Rule> | null>(null);
  const mine = state !== null && state.from === first ? state : null;
  const next = mine !== null ? mine.next : (first?.next ?? null);
  const loadMore = useCallback(() => {
    if (first === null || next === null || mine?.read === 'loading') return;
    const items = mine?.items ?? [];
    setState({ from: first, items, next, read: 'loading' });
    const query = { ...(topic !== undefined && { topic }), archived: true, before: next };
    readRulesPage(app.tasks, org, query).then(
      // an answer for an older read of the list is dropped
      (page) =>
        setState((now) =>
          now?.from === first ? { from: first, items: [...items, ...page.items], next: page.next, read: null } : now,
        ),
      (error: unknown) =>
        setState((now) => (now?.from === first ? { ...now, read: { code: requestErrorCode(error) } } : now)),
    );
  }, [app, org, topic, first, next, mine]);
  return {
    rules: mine?.items ?? [],
    hasMore: next !== null,
    loading: mine?.read === 'loading',
    failed: mine !== null && mine.read !== null && mine.read !== 'loading' ? mine.read.code : null,
    loadMore,
  };
}

/** The workgroups of `org` the reader reads as a member, in the organization's order (the runs are read per one). */
export function useReadableWorkgroups(org: string): readonly string[] {
  const { state, userId } = useOrgView(org);
  return useMemo(() => (state === null || userId === null ? [] : readableWorkgroups(state, userId)), [state, userId]);
}

/** The read of the first page of runs. */
export type RunsRead =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly page: Paged<Run> }
  | { readonly status: 'error'; readonly code: string };

/**
 * The runs of `rule` on the tasks of `wg`, newest first: the first `limit`, and the next pages on request (`loadMore`).
 * `wg` null reads nothing (the reader reads no workgroup). Every answer is checked against the request it answers.
 */
export function useRuns(org: string, rule: string, wg: string | null, limit: number) {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const key = `${org} ${rule} ${wg ?? ''} ${limit} ${round}`;
  const [first, setFirst] = useState<{ readonly key: string; readonly read: RunsRead } | null>(null);
  useEffect(() => {
    if (wg === null) return;
    let live = true;
    readRuns(app.tasks, org, rule, wg, limit).then(
      (page) => live && setFirst({ key, read: { status: 'ready', page } }),
      (error: unknown) => live && setFirst({ key, read: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, rule, wg, limit, key]);
  const read: RunsRead = first?.key === key ? first.read : { status: 'loading' };
  const page = read.status === 'ready' ? read.page : null;
  const [state, setState] = useState<More<Run> | null>(null);
  const mine = state !== null && state.from === page ? state : null;
  const next = mine !== null ? mine.next : (page?.next ?? null);
  const loadMore = useCallback(() => {
    if (wg === null || page === null || next === null || mine?.read === 'loading') return;
    const items = mine?.items ?? [];
    setState({ from: page, items, next, read: 'loading' });
    readRuns(app.tasks, org, rule, wg, limit, next).then(
      (more) =>
        setState((now) =>
          now?.from === page ? { from: page, items: [...items, ...more.items], next: more.next, read: null } : now,
        ),
      (error: unknown) =>
        setState((now) => (now?.from === page ? { ...now, read: { code: requestErrorCode(error) } } : now)),
    );
  }, [app, org, rule, wg, limit, page, next, mine]);
  const runs = useMemo(() => [...(page?.items ?? []), ...(mine?.items ?? [])], [page, mine]);
  return {
    read,
    runs,
    hasMore: next !== null,
    loading: mine?.read === 'loading',
    moreFailed: mine !== null && mine.read !== null && mine.read !== 'loading' ? mine.read.code : null,
    loadMore,
    reload: useCallback(() => setRound((value) => value + 1), []),
  };
}

/** Pulls the names a rule's actions show (the names of the workflows' statuses and of the resolutions) once per
 *  sign-in; only for a reader of the organization's scope. */
export function useActionNames(org: string, readable: boolean): void {
  const { app } = useAppEnv();
  useEffect(() => {
    if (!readable) return;
    loadWorkNames(app.tasks, org).catch(() => 0);
    loadResolutionNames(app.tasks, org).catch(() => 0);
  }, [app, org, readable]);
}
