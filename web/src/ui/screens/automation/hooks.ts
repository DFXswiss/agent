// The reads of the automation pages (ADR-906 section 8; work package WM-15a). The rules and their sealed names are read
// at every visit and after every write through `useConfigPage` of WM-19a (the hub's rows and the names of `rule.profile`
// read to the start, side by side; the rows of an earlier read stay while a new one runs), and with them the names the
// rules name - topics, statuses, resolutions (`readListNames`, `readRulePageNames`). Two reads of their own, also read again
// at every visit and after every write:
//
// - the archived rules of a full list after its first page (`useMoreRules`), and
// - the runs of a rule on the tasks of one workgroup (`useRuns`), whose workgroup the page lets the reader choose.
//
// Every read is guarded per request: an answer that comes after the page moved on - another organization, rule, topic or
// workgroup, a newer read of the list, an earlier visit of the same workgroup - is dropped, so a late answer never
// overwrites a newer one. A page keys its body by the identity it shows (the organization, the topic, the rule), so its
// state starts afresh when that identity changes.
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { AppSession } from '../../../core/account/session';
import { RequestError, requestErrorCode } from '../../../core/requests/client';
import { readableWorkgroups } from '../../../core/tasks/overview';
import {
  figuresDiffer,
  type FullReason,
  type Paged,
  readRuns,
  readRulesPage,
  type Rule,
  type RuleFigures,
  RULE_KIND,
  type RuleProfile,
  RULES_INCONSISTENT,
  ruleProfiles,
  type RunsPage,
} from '../../../core/work/automation';
import { readTopics } from '../../../core/tasks/tickets';
import { readResolutionNames, readWorkNames } from '../../../core/work/names';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import { type ConfigPage, useConfigPage } from '../work-config/hooks';

/** The rules of a list: the live ones and the first page of the archived ones (a full list), or the live ones alone;
 *  with the hub's figures of the scope, its `full` and the bound it names as the read of the live ones names them (null:
 *  named none). */
export interface RulesRead {
  readonly live: readonly Rule[];
  readonly archived: Paged<Rule> | null;
  readonly figures: RuleFigures | null;
  readonly full: boolean | null;
  readonly fullReason: FullReason | null;
}

/** The read of a list of rules (module comment): `topic` names the topic whose rules and the organization's are read,
 *  `archived` adds the first page of the archived ones. The hub answers the live and the archived rules in two requests,
 *  read side by side: when the figures of the two answers differ, a rule changed its state between them - one may then
 *  name a rule the other names too, or neither names it -, and both are read once more (never more than once). When the
 *  figures of that second pair differ again, a rule changed its state between those reads too: the pair is not given as
 *  the complete list, and the read fails with `RULES_INCONSISTENT` (the page says so and offers to read it again). The
 *  page shows one row per rule, the archived one winning (`oneRowPerRule`). */
export function useRulesRead(org: string, topic: string | undefined, archived: boolean): ConfigPage<RulesRead> {
  return useConfigPage(org, RULE_KIND, async (app: AppSession): Promise<RulesRead> => {
    // the names of the topics the rows name, side by side with the rules (it never fails)
    const named = readListNames(app, org);
    const query = { topic };
    const both = () =>
      Promise.all([
        readRulesPage(app.tasks, org, query),
        archived ? readRulesPage(app.tasks, org, { ...query, archived: true }) : Promise.resolve(null),
      ]);
    let [live, old] = await both();
    if (old !== null && figuresDiffer(live.figures, old.figures)) {
      [live, old] = await both();
      if (old !== null && figuresDiffer(live.figures, old.figures)) throw new RequestError(RULES_INCONSISTENT);
    }
    await named;
    return { live: live.items, archived: old, figures: live.figures, full: live.full, fullReason: live.fullReason };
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
  /** The first page these follow; another first page (a new read of the list) starts them afresh. */
  readonly from: Paged<T>;
  readonly items: readonly T[];
  readonly next: string | null;
  /** `null` while no read is on its way and the last one did not fail; `loading`; or the failure's code. */
  readonly read: null | 'loading' | { readonly code: string };
}

/**
 * The pages after `first`, read one at a time on request (`loadMore`, a call while one is on its way sends nothing).
 * The pages belong to the first page they follow: an answer for an older first page never lands on a newer one.
 */
export function useLaterPages<T>(first: Paged<T> | null, read: (before: string) => Promise<Paged<T>>) {
  const [state, setState] = useState<More<T> | null>(null);
  const mine = state !== null && state.from === first ? state : null;
  const next = mine !== null ? mine.next : (first?.next ?? null);
  const loadMore = () => {
    if (first === null || next === null || mine?.read === 'loading') return;
    const items = mine?.items ?? [];
    setState({ from: first, items, next, read: 'loading' });
    // the state is set above and only ever replaced by another one, so it is never null here
    const settle = (change: (now: More<T>) => More<T>) => setState((now) => (now!.from === first ? change(now!) : now));
    read(next).then(
      (page) => settle(() => ({ from: first, items: [...items, ...page.items], next: page.next, read: null })),
      (error: unknown) => settle((now) => ({ ...now, read: { code: requestErrorCode(error) } })),
    );
  };
  return {
    items: mine?.items ?? [],
    hasMore: next !== null,
    loading: mine?.read === 'loading',
    failed: mine !== null && mine.read !== null && mine.read !== 'loading' ? mine.read.code : null,
    loadMore,
  };
}

/** The archived rules after the first page of a full list (`first`): "Load more" reads the next page. */
export function useMoreRules(org: string, topic: string | undefined, first: Paged<Rule> | null) {
  const { app } = useAppEnv();
  const more = useLaterPages(first, (before) => readRulesPage(app.tasks, org, { topic, archived: true, before }));
  return { ...more, rules: more.items };
}

/** The workgroups of `org` the reader reads as a member, in the organization's order (the runs are read per one). */
export function useReadableWorkgroups(org: string): readonly string[] {
  const { state, userId } = useOrgView(org);
  return useMemo(() => (state === null || userId === null ? [] : readableWorkgroups(state, userId)), [state, userId]);
}

/** The read of the first page of runs. */
export type RunsRead =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly page: RunsPage }
  | { readonly status: 'error'; readonly code: string };

/**
 * The runs of `rule` on the tasks of `wg`, newest first: the first `limit`, and the next pages on request (`loadMore`),
 * with the hub's total of the first page (`total`, null from a hub of before it). `wg` null reads nothing (the reader
 * reads no workgroup). Every answer is checked against the request it answers. `written` counts the writes of the page:
 * each new value reads the runs again, as the page reads the rule again after every write (06-web.md section 12.1g).
 */
export function useRuns(org: string, rule: string, wg: string | null, limit: number, written = 0) {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  // every visit of a workgroup is a request of its own: coming back to one never takes the answer of an earlier visit
  // or the later pages that followed it
  const asked = `${org} ${rule} ${wg ?? ''} ${limit}`;
  const [visit, setVisit] = useState({ asked, n: 0 });
  if (visit.asked !== asked) setVisit({ asked, n: visit.n + 1 });
  const key = `${asked} ${visit.n} ${round} ${written}`;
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
  const more = useLaterPages(page, (before) => readRuns(app.tasks, org, rule, wg!, limit, before));
  const runs = useMemo(() => [...(page?.items ?? []), ...more.items], [page, more.items]);
  return {
    read,
    runs,
    total: page?.total ?? null,
    hasMore: more.hasMore,
    loading: more.loading,
    moreFailed: more.failed,
    loadMore: more.loadMore,
    reload: useCallback(() => setRound((value) => value + 1), []),
  };
}

/** Reads the names of the topics a list of rules shows again, beside the list's own read: at every visit and after
 *  every write (06-web.md section 12.2a). A failure leaves the page's words for a name not known here and never fails the
 *  list. Run inside the read of `useConfigPage`, so only for a reader of the organization's scope (invariant 16). */
export const readListNames = (app: AppSession, org: string): Promise<unknown> =>
  readTopics(app.tasks, org).catch(() => null);

/** Reads the names a rule's page shows again, beside the rule: the topics', the workflows' statuses' and the
 *  resolutions', at every visit and after every write (06-web.md section 12.2a), with the failure of `readListNames`. */
export const readRulePageNames = (app: AppSession, org: string): Promise<unknown> =>
  Promise.all([readTopics(app.tasks, org), readWorkNames(app.tasks, org), readResolutionNames(app.tasks, org)]).catch(
    () => null,
  );
