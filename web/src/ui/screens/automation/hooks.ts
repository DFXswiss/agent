// The reads of the automation pages (ADR-906 section 8; work package WM-15a). The rules and their sealed names are read
// at every visit and after every write through `useConfigPage` of WM-19a (the hub's rows and the names of `rule.profile`
// read to the start, side by side; the rows of an earlier read stay while a new one runs). Beside it, each started at
// once and read again at every visit and after every write (`useVisitRead`, 06-web.md sections 12.1g and 12.2a):
//
// - the names the page shows - topics, key prefixes, statuses, resolutions, members, workgroups (`usePageNames`),
// - the runs of a rule on the tasks of one workgroup (`useRuns`), whose workgroup the page lets the reader choose, and
// - on request, the archived rules of a full list after its first page (`useMoreRules`).
//
// A failed read is said by the calm read state with "Reload", a failed re-read above what the earlier read showed.
//
// A read made again - after a write, on "Reload" - reads every page the list has loaded, not only the first one
// (`readLoaded`), and shows them at once: what the reader scrolled to stays, as the hub holds it now.
//
// Every read is guarded per request: an answer that comes after the page moved on - another organization, rule, topic or
// workgroup, a newer read of the list, an earlier visit of the same workgroup - is dropped, so a late answer never
// overwrites a newer one. A page keys its body by the identity it shows (the organization, the topic, the rule), so its
// state starts afresh when that identity changes.
import { type MutableRefObject, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { AppSession } from '../../../core/account/session';
import { appendRows } from '../../../core/org/pages';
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
import { PROFILE_KINDS } from '../../../core/tasks/directory';
import { pullEvents } from '../../../core/tasks/pull';
import { readTopics } from '../../../core/tasks/tickets';
import { readResolutionNames, readTopicKeys, readWorkNames } from '../../../core/work/names';
import type { HubReadView } from '../../calm/ReadState';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';
import { type ConfigPage, useConfigPage } from '../work-config/hooks';

/** The pages of a list read as one: the hub's words of the first page, the items of all, how many pages they are. */
type Loaded<P> = P & { readonly pages: number };

/** Reads the first page, and the next ones up to as many as the list has loaded (`loaded`, asked before every page: one
 *  read by scrolling meanwhile counts too), one after the other; a failed one fails the read. */
async function readLoaded<P extends Paged<{ readonly id: string }>>(
  read: (before?: string) => Promise<P>,
  loaded: MutableRefObject<number>,
): Promise<Loaded<P>> {
  const first = await read();
  let items: readonly { readonly id: string }[] = first.items;
  let next = first.next;
  let pages = 1;
  while (next !== null && pages < loaded.current) {
    const page = await read(next);
    items = appendRows(items, page.items, (item) => item.id);
    next = page.next;
    pages += 1;
  }
  return { ...first, items, next, pages };
}

/** Keeps in `loadedRef` how many pages the list holds: those of `first` and the `later` ones; one before any read. */
function useLoadedPages(
  loadedRef: MutableRefObject<number>,
  first: { readonly pages: number } | null,
  later: number,
): void {
  // before the effects that read: a list that starts afresh asks for one page
  useLayoutEffect(() => {
    loadedRef.current = first === null ? 1 : first.pages + later;
  });
}

/** The rules of a list: the live ones and the loaded pages of the archived ones (a full list), or the newest
 *  `OVERVIEW_LIMIT` live ones alone (a landing page; `further`: the hub has more of them);
 *  with the hub's figures of the scope, its `full` and the bound it names as the read of the live ones names them (null:
 *  named none). */
export interface RulesRead {
  readonly live: readonly Rule[];
  readonly further: boolean;
  readonly archived: Loaded<Paged<Rule>> | null;
  readonly figures: RuleFigures | null;
  readonly full: boolean | null;
  readonly fullReason: FullReason | null;
}

/** The read of a list of rules (module comment): `topic` names the topic whose rules and the organization's are read,
 *  `archived` adds the archived ones, as many pages as the list has loaded (`loaded`); without it the read is a
 *  landing page's and asks for no more rules than it shows. The hub answers the live and the archived rules in two
 *  requests, read side by side: when the figures of the two answers differ, a rule changed its state between them - one
 *  may then name a rule the other names too, or neither names it -, and both are read once more (never more than once).
 *  When the figures of that second pair differ again, a rule changed its state between those reads too: the pair is not
 *  given as the complete list, and the read fails with `RULES_INCONSISTENT` (the page says so and offers to read it
 *  again). The page shows one row per rule, the archived one winning (`oneRowPerRule`). */
export function useRulesRead(
  org: string,
  topic: string | undefined,
  archived: boolean,
  loaded: MutableRefObject<number>,
): ConfigPage<RulesRead> {
  return useConfigPage(org, RULE_KIND, async (app: AppSession): Promise<RulesRead> => {
    const query = { topic };
    const live = archived ? query : { ...query, limit: OVERVIEW_LIMIT };
    const both = () =>
      Promise.all([
        readRulesPage(app.tasks, org, live),
        archived
          ? readLoaded((before) => readRulesPage(app.tasks, org, { ...query, archived: true, before }), loaded)
          : Promise.resolve(null),
      ]);
    let [now, old] = await both();
    if (old !== null && figuresDiffer(now.figures, old.figures)) {
      [now, old] = await both();
      if (old !== null && figuresDiffer(now.figures, old.figures)) throw new RequestError(RULES_INCONSISTENT);
    }
    const { items, next, figures, full, fullReason } = now;
    return { live: items, further: next !== null, archived: old, figures, full, fullReason };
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
  /** How many pages the items are. */
  readonly pages: number;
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
    const pages = mine?.pages ?? 0;
    setState({ from: first, items, next, pages, read: 'loading' });
    // the state is set above and only ever replaced by another one, so it is never null here
    const settle = (change: (now: More<T>) => More<T>) => setState((now) => (now!.from === first ? change(now!) : now));
    read(next).then(
      (page) =>
        settle(() => ({
          from: first,
          items: [...items, ...page.items],
          next: page.next,
          pages: pages + 1,
          read: null,
        })),
      (error: unknown) => settle((now) => ({ ...now, read: { code: requestErrorCode(error) } })),
    );
  };
  return {
    items: mine?.items ?? [],
    pages: mine?.pages ?? 0,
    hasMore: next !== null,
    loading: mine?.read === 'loading',
    failed: mine !== null && mine.read !== null && mine.read !== 'loading' ? mine.read.code : null,
    loadMore,
  };
}

/** The archived rules after the pages the read of a full list gave (`first`), read page by page as it is scrolled;
 *  `loaded` then says how many pages the list holds, for the next read of it (`useRulesRead`). */
export function useMoreRules(
  org: string,
  topic: string | undefined,
  first: Loaded<Paged<Rule>> | null,
  loaded: MutableRefObject<number>,
) {
  const { app } = useAppEnv();
  const more = useLaterPages(first, (before) => readRulesPage(app.tasks, org, { topic, archived: true, before }));
  useLoadedPages(loaded, first, more.pages);
  return { ...more, rules: more.items };
}

/** The workgroups of `org` the reader reads as a member, in the organization's order (the runs are read per one). */
export function useReadableWorkgroups(org: string): readonly string[] {
  const { state, userId } = useOrgView(org);
  return useMemo(() => (state === null || userId === null ? [] : readableWorkgroups(state, userId)), [state, userId]);
}

/** A read of a page at this visit: `idle` while there is nothing to read, `loading` until the newest request answered,
 *  then its answer or its failure. `value` is the last answer of the same identity: it stays while the read runs again
 *  and after that re-read failed, so the page says the failure above it (06-web.md section 12.1g). */
export type VisitRead<T> =
  | { readonly status: 'idle'; readonly value: null }
  | { readonly status: 'loading'; readonly value: T | null }
  | { readonly status: 'ready'; readonly value: T }
  | { readonly status: 'error'; readonly code: string; readonly value: T | null };

/**
 * Reads `load` at this visit, again after every write of the page (each new `written`) and on request (`reload`).
 * `identity` names what is read - null reads nothing (`idle`); an answer of another identity is never shown, also not
 * as the earlier answer, and an answer after the page moved on is dropped. `load` is read with the render that changed
 * the request.
 */
export function useVisitRead<T>(
  identity: string | null,
  written: number,
  load: () => Promise<T>,
): { readonly read: VisitRead<T>; readonly reload: () => void } {
  const [round, setRound] = useState(0);
  const key = identity === null ? null : `${identity}\n${written}\n${round}`;
  const [answer, setAnswer] = useState<{
    readonly identity: string;
    readonly key: string;
    readonly value: T | null;
    readonly code: string | null;
  } | null>(null);
  useEffect(() => {
    if (identity === null || key === null) return;
    let live = true;
    load().then(
      (value) => live && setAnswer({ identity, key, value, code: null }),
      (error: unknown) =>
        live &&
        setAnswer((before) => ({
          identity,
          key,
          value: before?.identity === identity ? before.value : null,
          code: requestErrorCode(error),
        })),
    );
    return () => {
      live = false;
    };
    // the key names the request: `load` belongs to the render that changed it
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  const mine = identity !== null && answer?.identity === identity ? answer : null;
  let read: VisitRead<T>;
  if (identity === null) read = { status: 'idle', value: null };
  else if (mine === null || mine.key !== key) read = { status: 'loading', value: mine?.value ?? null };
  else if (mine.code !== null) read = { status: 'error', code: mine.code, value: mine.value };
  else read = { status: 'ready', value: mine.value as T };
  return { read, reload };
}

/** A read as the calm read state takes it (`ReadState`, `StaleFailure`): no answer while it runs. */
export function visitView<T>(read: VisitRead<T>, reload: () => void): HubReadView {
  return {
    answer: read.status === 'ready' || read.status === 'error' ? read.value : null,
    error: read.status === 'error' ? read.code : null,
    reload,
  };
}

/** The read of the runs: `page` holds the pages shown as one - the newest answer, or while the runs are read again
 *  after a write and after that re-read failed, the page read before at this visit of the workgroup. */
export type RunsRead =
  | { readonly status: 'loading'; readonly page: Loaded<RunsPage> | null }
  | { readonly status: 'ready'; readonly page: Loaded<RunsPage> }
  | { readonly status: 'error'; readonly code: string; readonly page: Loaded<RunsPage> | null };

/**
 * The runs of `rule` on the tasks of `wg`, newest first: the first `limit`, and the next pages on request (`loadMore`),
 * with the hub's total of the first page (`total`, null from a hub of before it). `wg` null reads nothing (the reader
 * reads no workgroup). Every answer is checked against the request it answers. `written` counts the writes of the page:
 * each new value reads every loaded page of the runs again, as the page reads the rule again after every write
 * (06-web.md section 12.1g), and the runs read before stay shown meanwhile and after a failed re-read - never those of
 * another workgroup or of an earlier visit of it.
 */
export function useRuns(org: string, rule: string, wg: string | null, limit: number, written = 0) {
  const { app } = useAppEnv();
  // every visit of a workgroup is a request of its own: coming back to one never takes the answer of an earlier visit
  // or the later pages that followed it
  const asked = `${org} ${rule} ${wg ?? ''} ${limit}`;
  const [visit, setVisit] = useState({ asked, n: 0 });
  if (visit.asked !== asked) setVisit({ asked, n: visit.n + 1 });
  const loaded = useRef(1);
  const first = useVisitRead(wg === null ? null : `${asked} ${visit.n}`, written, () =>
    readLoaded((before) => readRuns(app.tasks, org, rule, wg!, limit, before), loaded),
  );
  const visitRead = first.read;
  const read: RunsRead =
    visitRead.status === 'ready'
      ? { status: 'ready', page: visitRead.value }
      : visitRead.status === 'error'
        ? { status: 'error', code: visitRead.code, page: visitRead.value }
        : { status: 'loading', page: visitRead.value };
  const page = read.page;
  const more = useLaterPages(page, (before) => readRuns(app.tasks, org, rule, wg!, limit, before));
  useLoadedPages(loaded, page, more.pages);
  const runs = useMemo(() => [...(page?.items ?? []), ...more.items], [page, more.items]);
  return {
    read,
    runs,
    total: page?.total ?? null,
    hasMore: more.hasMore,
    loading: more.loading,
    moreFailed: more.failed,
    loadMore: more.loadMore,
    reload: first.reload,
    /** The read for `StaleFailure`: a failed re-read above the runs read before. */
    view: visitView(visitRead, first.reload),
  };
}

/** The names each page of the rules shows beside its own read: the list the topics' (a row says its scope); the rule's
 *  page the topics', the key prefixes, the workflows' statuses' and own types', the resolutions' and the members' and
 *  workgroups' (who saved it, the values of its condition and actions, the keys of its runs' tasks, the choice of the
 *  workgroup); the full list of runs the members' and workgroups' and the key prefixes (the keys of its runs' tasks). */
export type PageNames = 'list' | 'rule' | 'runs';

/** The members' and workgroups' names of `org` (`PROFILE_KINDS`), read again: never once per sign-in (`pullOnce`). */
const readProfiles = (app: AppSession, org: string) => pullEvents(app.tasks, org, org, { kinds: PROFILE_KINDS });

const NAME_READS: Record<PageNames, (app: AppSession, org: string) => Promise<unknown>> = {
  list: (app, org) => readTopics(app.tasks, org),
  rule: (app, org) =>
    Promise.all([
      readTopics(app.tasks, org),
      readWorkNames(app.tasks, org),
      readResolutionNames(app.tasks, org),
      readProfiles(app, org),
    ]),
  runs: (app, org) => Promise.all([readProfiles(app, org), readTopicKeys(app.tasks, org)]),
};

/**
 * Reads the names a page shows (`PageNames`) into the store, beside the page's other reads: at every visit, after every
 * write (each new `written`) and on request (06-web.md section 12.2a). Only for a reader of the organization's scope
 * (`readable`, invariant 16): another reader reads nothing. A failure is said above the page with "Reload"
 * (`NamesFailure`); what the page shows stays, with the words for a name not known here.
 */
export function usePageNames(org: string, readable: boolean, written: number, which: PageNames) {
  const { app } = useAppEnv();
  return useVisitRead(readable ? `${org} ${which}` : null, written, () => NAME_READS[which](app, org));
}
