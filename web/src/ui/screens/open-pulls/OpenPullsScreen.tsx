// The open pull request overview of an organization (ADR-1516 as the owner's decision of 2026-12-18 on release #1560
// amends its section 4): a calm page like every other, without an exception to C2, C3, C14 or E-61.
//
// Since the owner's decision of 2026-12-19 (ADR-1516 sections 5 and 6) the overview is the landing page of the one
// entry "Pull Requests" at `/o/:org/pulls` (its former addresses `/o/:org/open-pulls` and `/open-pulls/all` lead here),
// each repository a link to its open pull requests (`RepoPullsScreen.tsx`), with the filter "Responsible person" in the
// calm filter bar (`usePersonFilter`) and a link to the pull request pages of the workgroups.
//
// - The landing page `/o/:org/pulls` (`Landing`) in the compact look the owner chose on 2026-12-18 instead of the
//   tiles, search card and controls of the DFX Work prototype: its head with the (i) of what it counts, its summary
//   (C14) in one line: the open pull requests of the repositories the hub holds a count of, and the repositories
//   without a current count, both as the hub computes them (E-58). Below it the first ten rows of the card table
//   "Organization" / "Repository" / "Open pull requests" in the hub's order (C3) and "Show all {n}" to the sub-page when
//   there are more. The search stays on the sub-page; the setting is reached from the navigation of the
//   organization.
// - The sub-page `/o/:org/pulls/repos` is the one place of the whole table (C4): every repository in the shared
//   sub-page shell, with its search, each row with the same three parts. With `?show=uncounted` it holds only the
//   repositories without a current count, which the hub names (`show=uncounted` of `open-counts`): as many as its
//   figure, with the way to all of them; the page selects none.
//
// The hub counts the repositories of the setting first and in its order, then the core repositories it does not name and
// every other repository of a GitHub owner with an active webhook into the hub, all alike. One of such an owner that it
// cannot read, or an archived one, is in no figure: the pages say how many there are (`Unreadable`), and an admin of the
// organization, whom the hub tells their names, finds each with its reason at the end of the sub-page's table. The same
// holds for one the hub has not read completely yet: its number for everybody, and for an admin its name with the
// reason (the first read runs, the newest try failed, or the hub waits for GitHub's rate limit) after the others.
//
// The organization and the repository are the hub's `owner/name` split at its first slash for display only
// (`splitRepo`), in the casing the hub answers; the key of a row, its `data-repo` and the search keep the full
// `owner/name`, so the identity of a row does not change. The repository's name is the link to its open pull requests.
//
// The rows are those repositories (the setting is edited at `/o/:org/settings/pull-overview`) as the hub answers
// them (`GET /v1/orgs/{org}/pulls/open-counts`, read with every visit and again on every live frame `pulls` of the org);
// a count the hub does not hold shows a dash, never a zero. The count is GitHub's open pull requests of the repository -
// drafts, every author and base, release pull requests and ignored ones -, a figure of its own beside the count "Open"
// of the repositories page, which counts only feature branches into the counting base; neither page shows the other's.
// The page computes nothing and keeps nothing across loads (owner rule 2026-12-10). Before the first answer it says
// that it reads; after a failed read it shows the failure with "Reload" and no row, never a stale or false figure.
//
// The landing page has the compact look the owner chose on 2026-12-18: the heading "<org> · Open pull requests" with
// "Agent API · HH:MM:SS · every 20 s" beside it - the time the page last read the hub, never a claim on how fresh
// GitHub's figures are -, the hub's summary in one line, and the three-column table in its card, at most 680 px wide
// in the middle of the shared page (`Page`), with rows of 52 px from `md`. The heading and the chart of the history
// above it span the whole content column (ADR-3757: a chart always fills the full width).
//
// One read of the org runs at a time: a live frame, "Reload" or the fallback that comes while one runs asks for at most
// one follow-up read, which starts when it ends, so frames faster than the answers neither pile up reads nor starve
// the page of an answer. Besides the live frames the page reads again every `FALLBACK_MS` while it is visible, at once
// when it becomes visible or its window gets the focus again, and after a reconnect of the live channel - the shared
// `useFreshReload`, never a clock of its own. An answer for another org, of an older read or after the page closed is
// dropped.
import '../../../core/i18n/lazy/repos';
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, Navigate, useLocation, useParams } from 'react-router-dom';
import { addressWith } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import {
  loadOpenCounts,
  type OpenCount,
  type OpenCounts,
  SHOW_KEY,
  SHOW_UNCOUNTED,
} from '../../../core/repos/openCounts';
import { selectDirectory } from '../../../core/tasks/directory';
import type { TasksContext } from '../../../core/tasks/pull';
import { sendErrorCode } from '../../../core/tasks/send';
import { Card } from '../../calm/Card';
import { FilterBar, type FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Info, InfoField } from '../../calm/Info';
import { Page } from '../../calm/Page';
import { type HubReadView, ReadState } from '../../calm/ReadState';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { TimeLabel } from '../../calm/TimeLabel';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { PEOPLE_KEY } from '../pulls/StalePeople';
import { useChanges } from '../repos/hooks';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { OpenPullHistory } from './OpenPullHistory';
import { useOpenView } from './openView';
import { usePeople } from '../tasks/tickets';
import { useQueryParam } from '../../calm/useQuery';
import { personName } from '../../names/names';
import { AGE_KEY } from '../../../core/pulls/age';
import { ALL, HIDDEN, MINE, NOBODY, PERSON_KEY } from '../../../core/pulls/filters';
import { pullsOnePageOn } from '../../../core/work/features';
import { AgeFilter } from './age';
import { useAgeChoice, useNamedChoices, usePersonChoice } from './filters';
import { REPO_KEY, WG_KEY } from './onePage';

/** `path` with the chosen person's query, the chosen age (ADR-1516 section 11) and the chosen workgroup as
 *  `useNamedChoices` names them, so a link keeps the choices ('' adds nothing). */
export function withPerson(path: string, person: string, age = '', wg = ''): string {
  const query = new URLSearchParams();
  if (person !== '') query.set(PERSON_KEY, person);
  if (age !== '') query.set(AGE_KEY, age);
  if (wg !== '') query.set(WG_KEY, wg);
  return query.size === 0 ? path : `${path}?${query.toString()}`;
}

/** The address of the landing page of `org`: the one entry "Pull Requests" (owner decision of 2026-12-19). */
export const openPullsPath = (org: string, person = '', age = '', wg = ''): string =>
  withPerson(`/o/${encodeURIComponent(org)}/pulls`, person, age, wg);

/** The address of the sub-page of every repository the overview counts. */
export const allReposPath = (org: string, person = '', age = '', wg = ''): string =>
  withPerson(`/o/${encodeURIComponent(org)}/pulls/repos`, person, age, wg);

/** The address of that sub-page with only the repositories the hub holds no current count of (`SHOW_KEY`), the ones its
 *  figure `uncounted` counts; `to` is the sub-page's address with the choices a link keeps. */
export const uncountedReposPath = (to: string): string => addressWith(to, { [SHOW_KEY]: SHOW_UNCOUNTED });

/** The address of the open pull requests of one counted repository (`owner/name` as the hub answers it): with the
 *  one page on the list of every open pull request with the repository as its filter (`listed`), else the repository's
 *  own page. An identifier without an owner has no page. */
export function repoPullsPath(
  org: string,
  repo: string,
  person: string,
  age: string,
  wg: string,
  listed = false,
): string | null {
  const { owner, name } = splitRepo(repo);
  if (owner === '') return null;
  if (listed) {
    return addressWith(withPerson(`/o/${encodeURIComponent(org)}/pulls/open`, person, age, wg), { [REPO_KEY]: repo });
  }
  return withPerson(
    `/o/${encodeURIComponent(org)}/pulls/repos/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`,
    person,
    age,
    wg,
  );
}

/** The filter "Responsible person" (ADR-1516 section 6) as a filter of the calm filter bar (C5): "All" (the bar's
 *  empty choice), then "Mine" and the people of the organization by name (as the organization's verified log names them;
 *  no read of its own); a person in the address who is no option is named as well, never shown as an ID. The choice
 *  stands in the address under `PERSON_KEY`, so a link, the back button and the live reads keep it; the bar shows it as
 *  a chip with "Reset". With the one page on, "All" is written as `all`, because an address without a person means
 *  "Mine" there (`filters.ts`). After the people stand the two choices that are no person (`isGroup`, ADR-1516 section
 *  16); a list of one workgroup's links (`groups` false) offers them only while the address names one. */
export function usePersonFilter(org: string, groups = true): FilterDef {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const onePage = useStore(pullsOnePageOn, app.store);
  const { choice } = usePersonChoice();
  const people = usePeople(org);
  const label = usePersonLabel(org);
  return useMemo(() => {
    const offered = [MINE, ...people.map((person) => person.id), ...(groups ? [NOBODY, HIDDEN] : [])];
    const values = choice === '' || offered.includes(choice) ? offered : [...offered, choice];
    return {
      key: PERSON_KEY,
      label: t('repos.open.person'),
      options: values.map((value) => ({ value, label: label(value) })),
      ...(onePage && { all: ALL }),
    };
  }, [t, choice, people, label, groups, onePage]);
}

/** The name of a choice of the filter "Responsible person" and of a bar of the one page: the same word in both places,
 *  so a click on a bar shows what it chose. */
export function usePersonLabel(org: string): (choice: string) => string {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return useCallback(
    (choice) => {
      if (choice === MINE) return t('repos.open.person.mine');
      if (choice === NOBODY) return t('repos.open.person.none');
      if (choice === HIDDEN) return t('repos.open.person.hidden');
      return personName(t, directory, choice);
    },
    [t, directory],
  );
}

/** The filter bar of the landing page with the one filter "Responsible person" (`usePersonFilter`), which shows the
 *  effective choice, the default of the one page included, and after it the (i) with what it filters (`hint`, by
 *  default the sentence of this page); with a second filter beside it (`aside`) one (i) after both, for both. */
export function PersonBar({
  org,
  hint,
  aside,
}: {
  readonly org: string;
  /** What the page's filter filters, in place of the sentence of this page. */
  readonly hint?: string;
  /** A second filter of the page beside the bar in the same row (the age filter of the one page, ADR-1516 section
   *  11), wrapping below it on a narrow screen. */
  readonly aside?: ReactNode;
}) {
  const { t } = useI18n();
  const filter = usePersonFilter(org);
  const filters = useMemo(() => [filter], [filter]);
  const { choice } = usePersonChoice();
  const [, write] = useQueryParam(PERSON_KEY);
  const info = (
    <Info topic={t(aside === undefined ? 'repos.open.person' : 'calm.filter.label')} testId="open-pulls.person.info">
      {hint ?? t('repos.open.person.hint')}
    </Info>
  );
  const bar = (
    <FilterBar
      filters={filters}
      values={{ [PERSON_KEY]: choice }}
      onChange={(_key, value) => write(value)}
      onReset={() => write(filter.all ?? null)}
      {...(aside === undefined && { info })}
      testId="open-pulls.filter"
    />
  );
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="open-pulls.person">
      {aside === undefined ? (
        bar
      ) : (
        <div className="flex min-w-0 flex-wrap items-end gap-4" data-testid="open-pulls.filters">
          {bar}
          {/* the (i) keeps to the last control of the row, so it never wraps onto a line of its own */}
          <InfoField info={info}>{aside}</InfoField>
        </div>
      )}
    </div>
  );
}

/** The fallback beside the live frames: the page reads again this often while it is visible (`useFreshReload`). */
export const FALLBACK_MS = 20_000;

/** A read of the Agent API for `org`: the answer, the code of the newest failure and "Reload". */
export interface OrgRead<T> extends HubReadView {
  readonly answer: T | null;
  /** When the newest answer of the Agent API for `org` arrived (Unix milliseconds), null before the first. */
  readonly readAt: number | null;
  /** Reads on from the answer the page holds, for a further page of a list (`useOrgRead`). */
  readonly further: () => void;
}

/** What a read is asked for: everything again, or only what the page wants beyond the answer it holds. */
type Extent = 'all' | 'further';

/** The read of the counts of `org`. */
export type OpenCountsRead = OrgRead<OpenCounts>;

/** What the hook keeps across renders to run one read at a time (module comment). */
interface ReadControl<T> {
  /** The org and the key of what the page shows now (`scope`), the read of it and the context it goes through. */
  org: string;
  load: ((tasks: TasksContext, held: T | null) => Promise<T>) | null;
  grows: (answer: T) => boolean;
  /** The newest answer of `org`, which a read of `further` goes on from; null before the first and once a read of
   *  everything failed, so the next read starts anew. */
  held: T | null;
  tasks: TasksContext;
  /** The number of the newest read started; an answer of an older one is dropped. */
  seq: number;
  /** The number and org of the read that runs, null while none runs. */
  running: number | null;
  runningOrg: string | null;
  /** The follow-up read of `org` asked for while one runs (at most one; everything wins), null for none. */
  queued: Extent | null;
  /** False once the page closed: nothing is set and nothing more is read. */
  alive: boolean;
}

/** The counts of `org`, read again on every live frame, on "Reload" and as the visible-only fallback, one read at a
 *  time with at most one follow-up (module comment). A failed read drops the rows it replaced, so no figure looks
 *  current that is not; the time of the newest answer stays. With `ready` false (the chosen person is not known yet,
 *  `usePersonChoice`) nothing is read; with `limit` only the first repositories are, and with `uncounted` only the ones
 *  the hub holds no current count of. */
export function useOpenCounts(
  org: string,
  person: string | null,
  age: string | null = null,
  ready = true,
  limit: number | null = null,
  uncounted = false,
): OpenCountsRead {
  const load = (tasks: TasksContext) => loadOpenCounts(tasks, org, person, age, limit, uncounted);
  return useOrgRead(org, `${person ?? ''} ${age ?? ''} ${limit ?? ''} ${String(uncounted)}`, ready ? load : null);
}

/** A read of `org` under `key` (what else it depends on, for example a repository and a page), run as the module
 *  comment says: again on every live frame `pulls` of the org, on "Reload" and as the visible-only fallback, one read
 *  at a time with at most one follow-up. A new org or key reads at once, and an answer of an older one is dropped, so a
 *  live refresh keeps what the page shows selected. `load` is the read of the current org and key, null while the page
 *  cannot name it yet: then nothing is read, and the first read starts with it. A failed read drops the answer it
 *  replaced; only while the page asks for more than the answer holds (`grows`: a further page of a list) the answer
 *  stays beside the error, which goes with the next answer, `reload` or `further`. `further` gives `load` the answer
 *  the page holds, to read only what comes after it; every other read gets null and reads everything. */
export function useOrgRead<T>(
  org: string,
  key: string,
  load: ((tasks: TasksContext, held: T | null) => Promise<T>) | null,
  grows: (answer: T) => boolean = () => false,
): OrgRead<T> {
  const { app } = useAppEnv();
  const changes = useChanges(org);
  const ready = load !== null;
  const scope = `${org}\n${key}`;
  const [state, setState] = useState<{
    readonly org: string;
    readonly answer: T | null;
    readonly error: string | null;
    readonly readAt: number | null;
  } | null>(null);
  const control = useRef<ReadControl<T>>({
    org: scope,
    load,
    grows,
    held: null,
    tasks: app.tasks,
    seq: 0,
    running: null,
    runningOrg: null,
    queued: null,
    alive: false,
  });
  const request = useCallback(function read(extent: Extent): void {
    // every caller runs while the page is open (`.finally` checks `alive` itself)
    const c = control.current;
    if (c.load === null) return;
    // a read of this org runs: one follow-up, however many asks come before it ends
    if (c.running !== null && c.runningOrg === c.org) {
      c.queued = c.queued === 'all' ? 'all' : extent;
      return;
    }
    const target = c.org;
    const seq = c.seq + 1;
    c.seq = seq;
    c.running = seq;
    c.runningOrg = target;
    c.queued = null;
    const current = () => c.alive && c.org === target && c.seq === seq;
    c.load(c.tasks, extent === 'further' ? c.held : null)
      .then(
        (answer) => {
          if (!current()) return;
          c.held = answer;
          setState({ org: target, answer, error: null, readAt: Date.now() });
        },
        (failure: unknown) => {
          if (!current()) return;
          if (extent === 'all') c.held = null;
          setState((before) => {
            const mine = before?.org === target ? before : null;
            const kept = mine !== null && mine.answer !== null && c.grows(mine.answer) ? mine.answer : null;
            return { org: target, answer: kept, error: sendErrorCode(failure), readAt: mine?.readAt ?? null };
          });
        },
      )
      .finally(() => {
        // a read of another org started meanwhile: that one runs now and owns the follow-up
        if (c.running !== seq) return;
        c.running = null;
        c.runningOrg = null;
        if (c.alive && c.queued !== null) read(c.queued);
      });
  }, []);
  const again = useCallback(() => request('all'), [request]);
  useEffect(() => {
    const c = control.current;
    c.alive = true;
    return () => {
      c.alive = false;
      c.queued = null;
    };
  }, []);
  // the first read, a new org (its read starts at once, a follow-up asked for the old org is dropped) and every live
  // frame of the org
  // the newest `load` of the current org and key, read by the next read that starts
  control.current.load = load;
  control.current.grows = grows;
  useEffect(() => {
    const c = control.current;
    c.tasks = app.tasks;
    if (c.org !== scope) {
      c.org = scope;
      c.held = null;
      c.queued = null;
    }
    again();
  }, [app, scope, ready, changes, again]);
  // the fallback (module comment): a read it asks for while one runs is the one follow-up of `request`
  useFreshReload(app.store, again, FALLBACK_MS, { focus: true });
  const ask = useCallback(
    (extent: Extent) => {
      // an answer that stayed beside an error: the error goes with the read that is asked for
      setState((before) => (before !== null && before.answer !== null ? { ...before, error: null } : before));
      request(extent);
    },
    [request],
  );
  const reload = useCallback(() => ask('all'), [ask]);
  const further = useCallback(() => ask('further'), [ask]);
  const mine = state?.org === scope ? state : null;
  return { answer: mine?.answer ?? null, error: mine?.error ?? null, readAt: mine?.readAt ?? null, reload, further };
}

/** The count of one repository: the number, or a dash where the hub holds none (a zero the hub counts is a zero). */
function Count({ open }: { readonly open: number | null }) {
  const { t, locale } = useI18n();
  return open === null ? (
    <span data-testid="open-pulls.absent">{t('repos.ci.absent')}</span>
  ) : (
    <>{formatNumber(open, locale)}</>
  );
}

/** The heading: the organization's name as the verified directory in the store already names it, then "Open pull requests";
 *  without a name "Open pull requests" alone. The page fetches no profile for it. Beside it the (i) with what the page counts. */
export function Heading({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const select = useMemo(() => selectDirectory(org), [org]);
  const name = useStore(select, app.store).orgName;
  return (
    <div className="flex min-w-0 items-center gap-x-1">
      <h1 className="min-w-0 text-lg font-bold text-gray-900 [overflow-wrap:anywhere]" data-testid="open-pulls.title">
        {name === null ? t('repos.open.heading.unnamed') : t('repos.open.heading', { org: name })}
      </h1>
      <Info topic={t('repos.open.title')} testId="open-pulls.info">
        {t('repos.open.intro')}
      </Info>
    </div>
  );
}

/** "Agent API · HH:MM:SS · every 20 s": the time of the newest answer of the Agent API and the fallback; nothing before
 *  the first answer. */
export function ReadAt({ at }: { readonly at: number | null }) {
  const { t, locale } = useI18n();
  if (at === null) return null;
  return (
    <p
      className="flex min-w-0 flex-wrap items-center gap-x-1 text-xs text-gray-600"
      data-testid="open-pulls.read-at"
      data-at={at}
    >
      <span>{t('repos.open.read-at')}</span>
      <span aria-hidden="true">·</span>
      <TimeLabel at={at} variant="log" testId="open-pulls.read-at.time" />
      <span aria-hidden="true">·</span>
      <span data-testid="open-pulls.read-at.fallback">
        {t('repos.open.fallback', { seconds: formatNumber(FALLBACK_MS / 1000, locale) })}
      </span>
    </p>
  );
}

/** The state of the read: "Reading…", or the failure with its reason and "Reload". */
export function Read({ read }: { readonly read: OpenCountsRead }) {
  return <ReadState read={read} failed="repos.open.failed" loading="repos.open.loading" testId="open-pulls" />;
}

/** The sentence of an overview without a repository. */
export function Empty() {
  const { t } = useI18n();
  return (
    <p className="text-sm text-gray-600" data-testid="open-pulls.empty">
      {t('repos.open.empty')}
    </p>
  );
}

/** The sentence of `UncountedEmpty` by what the hub says of its stored state; any other word is the neutral one. */
const UNCOUNTED_EMPTY: Readonly<Record<string, string>> = {
  true: 'repos.open.uncounted.empty',
  false: 'repos.open.uncounted.unnamed',
  unknown: 'repos.open.uncounted.unknown',
};

/** The sentence of the repositories without a current count (`?show=uncounted`) when the hub's answer holds no row:
 *  that every repository has a current count, or, while the hub's stored state does not name these repositories yet
 *  (`named` false, `OpenCounts.uncountedNamed`), that they follow. When the answer does not say whether it names them
 *  (`named` null: a hub from before that field, whose empty list can stand beside a figure above 0) the sentence says
 *  only what the answer holds - no repository is named - and claims a current count of none (Review 2 of #5365).
 *  Never the sentence of an overview without a repository (`Empty`), which is not what an empty answer says here. */
export function UncountedEmpty({ named }: { readonly named: boolean | null }) {
  const { t } = useI18n();
  const state = named === null ? 'unknown' : String(named);
  return (
    <p className="text-sm text-gray-600" data-testid="open-pulls.uncounted.empty" data-named={state}>
      {t(UNCOUNTED_EMPTY[state] ?? 'repos.open.uncounted.unknown')}
    </p>
  );
}

/** How many repositories stand outside every figure because the hub cannot read them or they are archived; nothing
 *  without one. An admin of the organization, whom the hub tells their names, gets the way to the page that lists each
 *  with its reason (`to`); any other member reads the number alone. A second sentence says how many the hub has not read
 *  completely yet, with the same way for an admin, whom the hub names these as well. */
export function Unreadable({ counts, to }: { readonly counts: OpenCounts; readonly to?: string }) {
  const { t, locale } = useI18n();
  const way = (named: number, testId: string) =>
    to !== undefined &&
    named > 0 && (
      <>
        {' '}
        <Link
          to={to}
          className="inline-flex min-h-11 items-center text-blue-800 underline md:min-h-6"
          data-testid={testId}
        >
          {t('repos.open.unreadable.link')}
        </Link>
      </>
    );
  return (
    <>
      {counts.unreadableTotal > 0 && (
        <p className="text-sm text-yellow-800" data-testid="open-pulls.unreadable" data-total={counts.unreadableTotal}>
          {t('repos.open.unreadable', { count: formatNumber(counts.unreadableTotal, locale) })}
          {way(counts.unreadable.length, 'open-pulls.unreadable.link')}
        </p>
      )}
      {counts.pendingTotal > 0 && (
        <p className="text-sm text-gray-600" data-testid="open-pulls.pending" data-total={counts.pendingTotal}>
          {t('repos.open.pending', { count: formatNumber(counts.pendingTotal, locale) })}
          {way(counts.pending.length, 'open-pulls.pending.link')}
        </p>
      )}
    </>
  );
}

/** The organization and the repository of the hub's `owner/name`, split at its first slash for display only and in the
 *  casing the hub answers (module comment). An identifier without an owner or a name before or after a slash - the hub
 *  answers none - is the repository alone, with an empty organization, so nothing is lost. */
export function splitRepo(slug: string): { readonly owner: string; readonly name: string } {
  const at = slug.indexOf('/');
  if (at <= 0 || at === slug.length - 1) return { owner: '', name: slug };
  return { owner: slug.slice(0, at), name: slug.slice(at + 1) };
}

const REPO_LINK =
  'font-medium text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 [overflow-wrap:anywhere]';

/** The repository's name as the link to its open pull requests in the Agent (the selection of a repository); the
 *  link names the whole `owner/name` for a screen reader. */
function RepoName({ org, repo, testId }: { readonly org: string; readonly repo: string; readonly testId: string }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const listed = useStore(pullsOnePageOn, app.store);
  const { person, age, wg } = useNamedChoices();
  const to = repoPullsPath(org, repo, person, age, wg, listed);
  const { name } = splitRepo(repo);
  if (to === null) {
    return (
      <span className="font-medium text-blue-800" data-testid={testId}>
        {name}
      </span>
    );
  }
  return (
    <Link to={to} className={REPO_LINK} aria-label={t('repos.open.repo.open', { repo })} data-testid={testId}>
      {name}
    </Link>
  );
}

/** The label of a cell for a screen reader on a phone, where the card table shows no head row (from `md` the column
 *  header names the cell). */
function PhoneLabel({ text }: { readonly text: string }) {
  return <span className="sr-only md:hidden">{text}: </span>;
}

/** The columns of the card table: the organization, the repository (blue) and GitHub's open pull requests of it (bold,
 *  at the end, in tabular figures), in the hub's order and without sorting. On a phone the repository is the first
 *  line and the second line holds the organization at its start and the count at its end (the place of kind
 *  `status`, which pushes the cells after it to the end). */
export function useColumns(org: string): Column<OpenCount>[] {
  const { t } = useI18n();
  const owner = t('repos.open.column.owner');
  const open = t('repos.open.column.open');
  return [
    {
      id: 'owner',
      header: owner,
      kind: 'status',
      cell: (row) => (
        <span className="text-sm text-gray-600" data-testid="open-pulls.owner">
          <PhoneLabel text={owner} />
          {splitRepo(row.repo).owner}
        </span>
      ),
    },
    {
      id: 'repo',
      header: t('repos.open.column.repo'),
      kind: 'title',
      cell: (row) => <RepoName org={org} repo={row.repo} testId="open-pulls.name" />,
    },
    {
      id: 'open',
      header: open,
      kind: 'num',
      cell: (row) => (
        <span className="font-sans text-sm font-bold tabular-nums text-gray-900">
          <PhoneLabel text={open} />
          <Count open={row.open} />
        </span>
      ),
    },
  ];
}

/** The compact landing page (module comment): the head with the time of the newest read, the hub's two figures in one
 *  line, and the card of the first ten repositories with "Show all {n}". */
function Landing({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const { choice, person, ready } = usePersonChoice();
  const { wg } = useNamedChoices();
  const { counts: read, course } = useOpenView(org, person, null, ready, OVERVIEW_LIMIT);
  const answer = read.answer;
  const columns = useColumns(org);
  // the summary (C14): the hub's two figures as they are (E-58)
  const figures = (counts: OpenCounts): Figure[] => [
    {
      id: 'total',
      label: t('repos.open.figure.total'),
      value: counts.total === null ? t('repos.ci.absent') : formatNumber(counts.total, locale),
    },
    {
      id: 'uncounted',
      label: t('repos.open.figure.uncounted'),
      value: formatNumber(counts.uncounted, locale),
      ...(counts.uncounted > 0 && { tone: 'warn' as const }),
    },
  ];
  return (
    <Page testId="open-pulls">
      {/* the heading and the chart across the whole content column: a chart fills the full width and never stands in
          the narrow column of the table below (ADR-3757) */}
      <div className="flex w-full min-w-0 flex-col gap-3" data-testid="open-pulls.top">
        <header className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <Heading org={org} />
          <ReadAt at={read.readAt} />
        </header>
        {/* the open pull requests over time, at the very top of the page directly below its heading, the summary
            directly after it (`OpenPullHistory`, ADR-1516 section 17, ADR-796 section 10); the filter "Responsible
            person" stands above the table and the chart reads its choice from the address as well; the total of this
            page is of every age, so the chart is too */}
        <OpenPullHistory org={org} age={null} read={course} />
      </div>
      <div className="mx-auto flex w-full min-w-0 max-w-[680px] flex-col gap-3">
        <Read read={read} />
        {/* one summary in every state, so the filter keeps its place in the tree (and its focus) while a new choice is
            read: the hub's figures and the table only with an answer that names repositories, never a stale one */}
        <Overview
          figures={answer !== null && answer.repos.length > 0 ? figures(answer) : []}
          inline
          total={answer?.reposTotal ?? 0}
          limit={OVERVIEW_LIMIT}
          allTo={allReposPath(org, choice, '', wg)}
          testId="open-pulls.overview"
        >
          {/* the filter of the table and of the chart above, directly above the table */}
          <PersonBar org={org} />
          {answer !== null &&
            (answer.repos.length === 0 ? (
              <Empty />
            ) : (
              // no number beside a title: the card has none, the hub's figures are the summary's (rule E-58)
              <Card testId="open-pulls.repos">
                <ResponsiveTable<OpenCount>
                  label={t('repos.open.label')}
                  columns={columns}
                  rows={answer.repos}
                  getKey={(row) => row.repo}
                  limit={OVERVIEW_LIMIT}
                  rowAttributes={(row) => ({ className: 'md:h-[52px]', 'data-repo': row.repo })}
                  testId="open-pulls.table"
                />
              </Card>
            ))}
        </Overview>
        {answer !== null && <Unreadable counts={answer} to={allReposPath(org, choice, '', wg)} />}
        <WorkgroupPulls org={org} />
      </div>
    </Page>
  );
}

/** The workgroup's own pull request pages (link a pull request, the filters, by responsible person, merged with
 *  obligations) stay a secondary route of this entry: one link to those of the default workgroup, whose level bar
 *  leads to every other workgroup the reader reads. Nothing before the organization's log is verified. */
function WorkgroupPulls({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  if (state === null) return null;
  return (
    <p className="text-sm" data-testid="open-pulls.workgroup">
      <Link
        to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(state.defaultWg)}/pulls`}
        className="inline-flex min-h-11 items-center font-medium text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8"
        data-testid="open-pulls.workgroup.link"
      >
        {t('repos.open.workgroup')}
      </Link>
    </p>
  );
}

/** `/o/:org/pulls`: the landing page; an address of the former workgroup landing page with its query `people`
 *  (`?people=1`, the table by responsible person) is replaced by the same address of the default workgroup's page,
 *  query and fragment kept. */
export function OpenPullsScreen() {
  const { org } = useParams() as { readonly org: string };
  const location = useLocation();
  const { state } = useOrgView(org);
  if (new URLSearchParams(location.search).has(PEOPLE_KEY)) {
    if (state === null) return <p className="p-4" data-testid="open-pulls.redirecting" />;
    return (
      <Navigate
        to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(state.defaultWg)}/pulls${location.search}${location.hash}`}
        replace
      />
    );
  }
  return <Landing org={org} />;
}

/** A former address of the overview (`/o/:org/open-pulls`, `/o/:org/open-pulls/all`) replaced by its address below
 *  the one entry, query and fragment kept. */
function Former({ to }: { readonly to: (org: string) => string }) {
  // the query and the fragment of the former address stay as they are (also a chosen person)
  const { org } = useParams() as { readonly org: string };
  const location = useLocation();
  return <Navigate to={`${to(org)}${location.search}${location.hash}`} replace />;
}

export function FormerOpenPulls() {
  return <Former to={(org) => openPullsPath(org)} />;
}

export function FormerAllOpenPulls() {
  return <Former to={(org) => allReposPath(org)} />;
}

/** A row of the full table: a repository with its count, or one outside the figures with the hub's `reason`: one the
 *  hub cannot read, or (`pending`) one it has not read completely yet. */
interface RepoLine extends OpenCount {
  readonly reason: string | null;
  readonly pending?: boolean;
}

/** The texts of the reasons the hub gives (`UnreadableRepo`); any other one reads as a failed read. */
const UNREADABLE_REASONS: Readonly<Record<string, string>> = {
  archived: 'repos.read.error.archived',
  not_installed: 'repos.read.error.not_installed',
  forbidden: 'repos.read.error.forbidden',
};

/** The texts of the reasons of a repository the hub has not read completely yet; any other one reads as not read yet. */
const PENDING_REASONS: Readonly<Record<string, string>> = {
  not_read_yet: 'repos.open.reason.not_read_yet',
  read_failing: 'repos.open.reason.read_failing',
  budget_pause: 'repos.open.reason.budget_pause',
};

/** The rows of the full table: the counted repositories in the hub's order, then the ones it cannot read, then the
 *  ones it has not read completely yet. */
const repoLines = (counts: OpenCounts): RepoLine[] => [
  ...counts.repos.map((item) => ({ ...item, reason: null })),
  ...counts.unreadable.map(({ name, reason }) => ({ repo: name, open: null, reason })),
  ...counts.pending.map(({ name, reason }) => ({ repo: name, open: null, reason, pending: true })),
];

/** One row of the full table: the organization, the repository and its count, as a row of the landing page shows
 *  them; each part is named for a screen reader. A repository the hub cannot read has its reason in place of the count
 *  and no link, because it has no list. The organization takes a third of the row at every width, so the parts
 *  of every row stand under each other; a long name breaks inside its part and the count stays at the end. */
function OpenPullLine({ item }: RowProps<RepoLine>) {
  const { t } = useI18n();
  const { org } = useParams() as { readonly org: string };
  const { owner, name } = splitRepo(item.repo);
  return (
    <div className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-4 gap-y-1" data-testid="open-pulls.all.row">
      <span
        className="w-1/3 min-w-0 shrink-0 text-sm text-gray-600 [overflow-wrap:anywhere]"
        data-testid="open-pulls.all.owner"
      >
        <span className="sr-only">{t('repos.open.column.owner')}: </span>
        {owner}
      </span>
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]" data-testid="open-pulls.all.name">
        <span className="sr-only">{t('repos.open.column.repo')}: </span>
        {item.reason === null ? <RepoName org={org} repo={item.repo} testId="open-pulls.all.link" /> : name}
      </span>
      {item.reason === null ? (
        <span className="ml-auto text-right text-sm tabular-nums text-gray-700" data-testid="open-pulls.all.open">
          <span className="sr-only">{t('repos.open.column.open')}: </span>
          <Count open={item.open} />
        </span>
      ) : item.pending === true ? (
        <span
          className="ml-auto min-w-0 text-right text-sm text-gray-700 [overflow-wrap:anywhere]"
          data-testid="open-pulls.all.pending"
          data-reason={item.reason}
        >
          {t(PENDING_REASONS[item.reason] ?? 'repos.open.reason.not_read_yet')}
        </span>
      ) : (
        <span
          className="ml-auto min-w-0 text-right text-sm text-red-800 [overflow-wrap:anywhere]"
          data-testid="open-pulls.all.unreadable"
          data-reason={item.reason}
        >
          {t(UNREADABLE_REASONS[item.reason] ?? 'repos.read.error.other')}
        </span>
      )}
    </div>
  );
}

const countKey = (item: OpenCount): string => item.repo;

function All({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const { person, ready } = usePersonChoice();
  const { age } = useAgeChoice();
  const named = useNamedChoices();
  // only the repositories without a current count: the hub names exactly these, and the page filters none
  const [show] = useQueryParam(SHOW_KEY);
  const only = show === SHOW_UNCOUNTED;
  const read = useOpenCounts(org, person, age, ready, null, only);
  const filter = usePersonFilter(org);
  const filters = useMemo(() => [filter], [filter]);
  const answer = read.answer;
  const total = answer?.total ?? null;
  const items = useMemo(
    () => (answer === null ? [] : only ? answer.repos.map((item) => ({ ...item, reason: null })) : repoLines(answer)),
    [answer, only],
  );
  return (
    <FullListPage<RepoLine>
      title={t(only ? 'repos.open.uncounted.title' : 'repos.open.all.title')}
      back={{ to: openPullsPath(org, named.person, named.age, named.wg), label: t('repos.open.back') }}
      intro={
        <>
          <AgeFilter />
          {only ? (
            <>
              {answer !== null && (
                <p
                  className="text-sm text-gray-700"
                  data-testid="open-pulls.all.uncounted"
                  data-count={answer.uncounted}
                >
                  {t('repos.open.figure.uncounted')}:{' '}
                  <span className="tabular-nums">{formatNumber(answer.uncounted, locale)}</span>
                </p>
              )}
              <Link
                className="inline-flex min-h-11 items-center text-sm text-blue-800 underline md:min-h-6"
                to={allReposPath(org, named.person, named.age, named.wg)}
                data-testid="open-pulls.all.every"
              >
                {t('repos.open.uncounted.every')}
              </Link>
            </>
          ) : (
            <>
              {total !== null && (
                <p className="text-sm text-gray-700" data-testid="open-pulls.all.total" data-total={total}>
                  {t('repos.open.figure.total')}: <span className="tabular-nums">{formatNumber(total, locale)}</span>
                </p>
              )}
              {answer !== null && <Unreadable counts={answer} />}
            </>
          )}
        </>
      }
      filters={filters}
      // the one number of the page is the hub's, of the pull requests: it counts no rows
      uncounted
      listId="open-pulls.all"
      items={items}
      // the age filter stands outside the shell
      narrowedBy={age ?? ''}
      getKey={countKey}
      Row={OpenPullLine}
      rowAttributes={(item) => ({ 'data-repo': item.repo })}
      text={countKey}
      searchLabel={t('repos.open.all.search')}
      ready={answer !== null}
      empty={
        answer === null ? (
          <Read read={read} />
        ) : only ? (
          <UncountedEmpty named={answer.uncountedNamed ?? null} />
        ) : (
          <Empty />
        )
      }
      testId="open-pulls.all"
    />
  );
}

export function AllOpenPullsScreen() {
  const { org } = useParams() as { readonly org: string };
  return <All org={org} />;
}
