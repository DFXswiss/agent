// The rows behind the figures of a GitHub owner's overview page (ADR-2895): `/github/:owner/tests`, `.../endpoints` and
// `.../ignored` (the ignored ones of both lists), each the shared sub-page shell (`FullListPage`) with filters by
// repository, state and branch in the address, a search over the repository and the name of an entry, and the order by
// name beside the hub's, the worst first. The hub filters, orders and pages (`GET /v1/orgs/{org}/github/{owner}/
// entries`), and says how many rows match; the page counts nothing. It names the repositories whose list is
// absent or not up to date, so a missing row is never read as "none". The state `skipped` of the test runs answers every
// ignored test of `develop`: the ignored runs and the tests the code skips, each with its file and line (ADR-3234).
import '../../../core/i18n/lazy/github-owner';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  type Entry,
  ENTRY_FILTERS,
  type EntryPage,
  type EntryQuery,
  type IgnoredCell,
  LIST_BRANCHES,
  type ListFile,
  type ListName,
  loadEntries,
  SKIPPED,
  TESTS,
} from '../../../core/github/owner';
import type { TasksContext } from '../../../core/tasks/pull';
import { sendErrorCode } from '../../../core/tasks/send';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { StateLabel } from '../../calm/StateLabel';
import { TimeLabel } from '../../calm/TimeLabel';
import type { Tone } from '../../calm/tone';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { BUTTON } from '../members/ActionDialog';
import { useListSorts } from '../task/work/sorts';
import { NoOwner, useAnyChange, useOrgs } from './OwnerScreen';
import { bareName, Expiry, ownerPath, TargetLabel, useCount, useResult, wordOf } from './parts';

type Item = Entry & { readonly org: string; readonly now: number };
type Status =
  | { readonly kind: 'loading' }
  /** `repo` is the repository asked for, '' for all of them. */
  | { readonly kind: 'none'; readonly repo: string }
  | { readonly kind: 'error'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly org: string;
      readonly page: EntryPage;
      readonly entries: readonly Entry[];
      readonly more: boolean;
      /** The read of the next page failed. */
      readonly failed: boolean;
      /** The code of the last read of the rows shown when it failed: they are those of the read before. */
      readonly old: string | null;
    };

type Ready = Extract<Status, { readonly kind: 'ready' }>;

const LOADING: Status = { kind: 'loading' };
/** A status with the query it is of. */
interface Held {
  readonly of: string;
  readonly status: Status;
}

/** The name of a row: a test the code skips by its file and line. */
const nameOf = ({ entry, marker }: Entry) => (marker === null ? entry : `${entry}:${marker.line}`);
const rowText = (entry: Entry) => `${entry.repo} ${nameOf(entry)}`;
const rowKey = (entry: Entry) => `${entry.repo} ${entry.list} ${nameOf(entry)}`;

/** The rows of a further page after the ones shown; a row that moved between two pages stands once. */
function append(shown: readonly Entry[], next: readonly Entry[]): readonly Entry[] {
  const known = new Set(shown.map(rowKey));
  return [...shown, ...next.filter((entry) => !known.has(rowKey(entry)))];
}

const STATE_TONE: Readonly<Record<Entry['state'], Tone>> = {
  red: 'bad',
  due: 'warn',
  fresh: 'good',
  ignored: 'neutral',
};

function EntryLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const result = useResult()(item);
  // the result stands beside the reason, unless the reason says it already or there is none
  const known = item.marker === null && item.reason !== 'never' && item.reason !== 'unreadable';
  const said = item.list === TESTS && item.reason === 'failed';
  const time = (key: string, at: string | null, expires = false) =>
    at !== null && (
      <span className="inline-flex min-w-0 flex-wrap items-center gap-x-1">
        {t(key)} {expires ? <Expiry at={at} now={item.now} /> : <TimeLabel at={Date.parse(at)} now={item.now} />}
      </span>
    );
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="github-owner.entry" data-state={item.state}>
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{nameOf(item)}</span>
        <span className="text-sm text-gray-600">{bareName(item.repo)}</span>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700">
        <StateLabel label={t(`github-owner.entry.${item.state}`)} tone={STATE_TONE[item.state]} code={item.state} />
        {item.marker !== null && (
          <span data-testid="github-owner.entry.marker">{t(`github-owner.marker.${item.marker.kind}`)}</span>
        )}
        {known && !said && <span data-testid="github-owner.entry.result">{result.text}</span>}
        {item.reason !== null && (
          <span data-testid="github-owner.entry.reason">
            {t(`github-owner.reason.${wordOf(item.reason, item.list)}`)}
          </span>
        )}
        {item.slow && <StateLabel label={t('github-owner.entry.slow')} tone="bad" />}
        {item.invalid && <StateLabel label={t('github-owner.entry.invalid')} tone="bad" />}
        {time(item.list === TESTS ? 'github-owner.entry.at' : 'github-owner.entry.measured', item.at)}
        {item.state === 'ignored'
          ? time('github-owner.entry.ignored-until', item.ignoredUntil, true)
          : item.state === 'fresh' && time('github-owner.entry.due-at', item.dueAt)}
        {item.marker === null && (item.state === 'ignored' || item.target !== null) && (
          <TargetLabel org={item.org} entry={item} />
        )}
      </div>
    </div>
  );
}

/** The rows in the first of `orgs` that maintains a repository of `owner`, page by page until `enough` of them are
 *  read, null when none does. When a page after the `depth` rows already shown cannot be read, what was read before it
 *  still counts and `failed` says it; a page of those rows fails the whole read. */
async function read(
  context: TasksContext,
  orgs: readonly string[],
  owner: string,
  query: EntryQuery,
  depth: number,
  enough: (rows: number) => boolean,
) {
  for (const org of orgs) {
    try {
      let page = await loadEntries(context, org, owner, query);
      let { entries } = page;
      while (page.next !== null && !enough(entries.length)) {
        try {
          page = await loadEntries(context, org, owner, { ...query, after: page.next });
        } catch (error) {
          if (entries.length < depth) throw error;
          return { org, page, entries, failed: true };
        }
        entries = append(entries, page.entries);
      }
      return { org, page, entries, failed: false };
    } catch (error) {
      if (sendErrorCode(error) !== 'not_found') throw error;
    }
  }
  return null;
}

/** The rows of `query`, and the pages after them as the reader scrolls. A live frame reads as many rows again as are
 *  shown, so nobody is thrown back to the first page. One read is under way at a time: a frame that arrives meanwhile
 *  asks for one more after it, and a further page asked for meanwhile comes with it, so frames in quick succession hold
 *  back neither. Only another query drops the read under way. A failed read leaves the rows shown as they are. */
function useEntries(owner: string, orgs: string | null, query: EntryQuery) {
  const { app } = useAppEnv();
  const changes = useAnyChange(orgs);
  const [held, setHeld] = useState<Held>({ of: '', status: LOADING });
  const [turn, setTurn] = useState(0);
  /** The read under way: the query it is of (null: none), whether one more has to follow it, and whether the reader
   *  asked for a further page meanwhile. */
  const lane = useRef({ generation: 0, of: null as string | null, again: false, more: false });
  /** How many rows of which query are shown. */
  const shown = useRef({ of: '', rows: 0 });
  const { list, repo, branch, state } = query;
  const of = JSON.stringify([owner, orgs, list, repo, branch, state]);
  // rows of another filter are none of this one: until its own are there, the page reads
  const status = held.of === of ? held.status : LOADING;
  const setStatus = useCallback((next: Status) => setHeld({ of, status: next }), [of]);

  /** Takes the lane for a read; `current` says whether it still is the newest one, `end` gives the lane back. */
  const enter = useCallback(() => {
    const mine = lane.current.generation + 1;
    lane.current = { generation: mine, of, again: false, more: false };
    return {
      current: () => lane.current.generation === mine,
      end: () => {
        const { again } = lane.current;
        lane.current = { generation: mine, of: null, again: false, more: false };
        if (again) setTurn((value) => value + 1);
      },
    };
  }, [of]);

  // a page that was left asks for nothing more
  useEffect(
    () => () => {
      lane.current = { generation: lane.current.generation + 1, of: null, again: false, more: false };
    },
    [],
  );

  useEffect(() => {
    if (orgs === null) return;
    if (lane.current.of === of) {
      lane.current.again = true;
      return;
    }
    const { current, end } = enter();
    const depth = shown.current.of === of ? shown.current.rows : 0;
    const enough = (rows: number) => {
      if (!current()) return true;
      if (rows < depth) return false;
      const { more } = lane.current;
      lane.current.more = false;
      return !more;
    };
    read(app.tasks, orgs === '' ? [] : orgs.split(' '), owner, { list, repo, branch, state }, depth, enough).then(
      (found) => {
        if (!current()) return;
        shown.current = { of, rows: found?.entries.length ?? 0 };
        setStatus(
          found === null ? { kind: 'none', repo: repo ?? '' } : { kind: 'ready', ...found, more: false, old: null },
        );
        end();
      },
      (error: unknown) => {
        if (!current()) return;
        const code = sendErrorCode(error);
        setHeld((last) => ({
          of,
          status:
            last.of === of && last.status.kind === 'ready'
              ? { ...last.status, more: false, old: code }
              : { kind: 'error', code },
        }));
        end();
      },
    );
  }, [app, owner, orgs, list, repo, branch, state, of, changes, turn, enter, setStatus]);

  /** The page after the rows of `from`; the list asks for it only while there is one and none is being read. */
  const loadMore = useCallback(
    (from: Ready) => {
      setStatus({ ...from, more: true, failed: false });
      if (lane.current.of !== null) {
        lane.current.more = true;
        return;
      }
      const { current, end } = enter();
      const { org, page, entries } = from;
      loadEntries(app.tasks, org, owner, { list, repo, branch, state, after: page.next! }).then(
        (next) => {
          if (!current()) return;
          const all = append(entries, next.entries);
          shown.current = { of, rows: all.length };
          setStatus({ ...from, page: next, entries: all, more: false, failed: false });
          end();
        },
        () => {
          if (!current()) return;
          // the rows stay, and the list says it at its end
          setStatus({ ...from, more: false, failed: true });
          end();
        },
      );
    },
    [app, owner, list, repo, branch, state, of, enter, setStatus],
  );
  const retry = useCallback(() => setTurn((value) => value + 1), []);
  // the repositories to choose from stay while the rows of another filter are read
  const repos = held.status.kind === 'ready' ? held.status.page.repos : undefined;
  return { status, repos, loadMore, retry };
}

/** Whether a repository keeps none of the lists asked for: a fact, not a read that is still to come. */
const keepsNone = (files: readonly ListFile[]) => files.every((file) => file.state === 'none');

/** The hub's number of the rows where the list names none itself, and which repositories have no list or none that is up
 *  to date. */
function Intro({ page, filtered }: { readonly page: EntryPage; readonly filtered: boolean }) {
  const { t } = useI18n();
  const count = useCount();
  const names = (wanted: (files: readonly ListFile[], old: boolean, markers: IgnoredCell | null) => boolean) =>
    page.repos
      .filter((repo) => wanted(Object.values(repo.lists), repo.problem !== null, repo.markers))
      .map((repo) => bareName(repo.repo))
      .join(', ');
  // a repository has no data only while the hub holds no row of any list asked for; with rows of one of them, a list
  // that is not up to date makes it old, and one it does not keep changes nothing
  const absent = (files: readonly ListFile[], markers: IgnoredCell | null) =>
    files.every((file) => file.counts === null) && (markers === null || markers.count === null);
  const bare = (files: readonly ListFile[], markers: IgnoredCell | null) =>
    keepsNone(files) && (markers === null || markers.state === 'none');
  const none = names((files, _old, markers) => bare(files, markers));
  const unread = names((files, _old, markers) => absent(files, markers) && !bare(files, markers));
  const stale = names(
    (files, old, markers) =>
      !absent(files, markers) &&
      !bare(files, markers) &&
      (old ||
        [...files, ...(markers === null ? [] : [markers])].some(
          ({ state }) => state !== 'current' && state !== 'none',
        )),
  );
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm text-gray-700">
      {/* the list names its number itself once every row is loaded and no filter is set (E-101) */}
      {page.total !== null && (page.next !== null || (filtered && page.total > 0)) && (
        <p role="status" data-testid="github-owner.entries.total" data-total={page.total}>
          {count('github-owner.entries.total', page.total, true).replace('{branch}', page.branch)}
        </p>
      )}
      {none !== '' && <p data-testid="github-owner.entries.none">{t('github-owner.entries.none', { repos: none })}</p>}
      {unread !== '' && (
        <p data-testid="github-owner.entries.unread">{t('github-owner.entries.unread', { repos: unread })}</p>
      )}
      {stale !== '' && (
        <p data-testid="github-owner.entries.stale">{t('github-owner.entries.stale', { repos: stale })}</p>
      )}
    </div>
  );
}

const orUndefined = (value: string): string | undefined => (value === '' ? undefined : value);

function Entries({ page }: { readonly page: ListName | 'ignored' }) {
  const { owner = '' } = useParams();
  const [wanted] = useQueryParam('org');
  const known = useOrgs();
  // the organization the figure is of comes with its link; an address without one, or with another, asks each
  const orgs = known !== null && known.split(' ').includes(wanted) ? wanted : known;
  return <Rows key={JSON.stringify([owner, orgs])} owner={owner} orgs={orgs} page={page} />;
}

/** The page of one owner in one set of organizations, with a state of its own (as the overview's `Visit`). */
function Rows(props: { owner: string; orgs: string | null; page: ListName | 'ignored' }) {
  const { owner, orgs, page } = props;
  const { t, error } = useI18n();
  const [repo] = useQueryParam('repo');
  const [state] = useQueryParam('state');
  const [chosen] = useQueryParam('branch');
  // the hub answers the skipped tests of one branch alone
  const skipped = page === TESTS && state === SKIPPED;
  const branch = skipped ? '' : chosen;
  const { status, repos, loadMore, retry } = useEntries(owner, orgs, {
    list: page === 'ignored' ? undefined : page,
    repo: orUndefined(repo),
    branch: orUndefined(branch),
    state: page === 'ignored' ? 'ignored' : orUndefined(state),
  });
  const ready = status.kind === 'ready' ? status : null;
  const filters = useMemo<FilterDef[]>(() => {
    const names = (repos ?? []).map((item) => bareName(item.repo));
    // the repository of the address stays a choice of the filter while the hub names none
    if (repo !== '' && !names.some((name) => name.toLowerCase() === repo.toLowerCase())) names.push(repo);
    return [
      {
        key: 'repo',
        label: t('github-owner.filter.repo'),
        options: names.map((name) => ({ value: name, label: name })),
      },
      ...(page === 'ignored'
        ? []
        : [
            {
              key: 'state',
              label: t('github-owner.filter.state'),
              options: [
                ...ENTRY_FILTERS.filter((name) => name !== 'slow' || page !== TESTS),
                ...(page === TESTS ? [SKIPPED] : []),
              ].map((name) => ({ value: name, label: t(`github-owner.entry.${wordOf(name, page)}`) })),
            },
          ]),
      ...(skipped
        ? []
        : [
            {
              key: 'branch',
              label: t('github-owner.filter.branch'),
              // the lists of a branch stand alone: without a choice the hub answers develop, never both
              emptyLabel: 'develop',
              options: LIST_BRANCHES.filter((name) => name !== 'develop').map((name) => ({ value: name, label: name })),
            },
          ]),
    ];
  }, [t, repo, repos, page, skipped]);
  const items = useMemo<Item[]>(
    () =>
      ready === null
        ? []
        : ready.entries.map((entry) => ({ ...entry, org: ready.org, now: Date.parse(ready.page.now) })),
    [ready],
  );
  const sorts = useListSorts(
    items,
    rowKey,
    { given: { label: t('github-owner.entries.sort.worst') }, name: nameOf },
    ready === null
      ? undefined
      : { hasMore: ready.page.next !== null, loading: ready.more, failed: ready.failed, loadMore: () => loadMore(ready) },
  );
  // the hub names every repository of the owner beside the rows of the one in the address: that one's lists count there
  const asked = (all: EntryPage['repos']) =>
    repo === '' ? all : all.filter((item) => bareName(item.repo).toLowerCase() === repo.toLowerCase());
  // with a repository in the address the hub knows no such one: the filters stay, so another can be chosen
  if (status.kind === 'none' && status.repo === '') return <NoOwner owner={owner} />;
  const title = page === 'ignored' ? 'ignored' : page === TESTS ? 'tests' : 'times';
  const failure = (key: string, code: string) => (
    <div
      role="alert"
      className="flex flex-col items-start gap-2 text-sm text-red-800"
      data-testid="github-owner.entries.failed"
      data-code={code}
    >
      <p>{t(key, { error: error(code).title })}</p>
      <button type="button" className={BUTTON} onClick={retry} data-testid="github-owner.entries.retry">
        {t('github-owner.retry')}
      </button>
    </div>
  );
  return (
    <FullListPage<Item>
      title={t(`github-owner.entries.${title}`, { owner })}
      back={{ to: ownerPath(owner), label: t('github-owner.entries.back', { owner }) }}
      listId="github-owner.entries"
      items={items}
      getKey={rowKey}
      Row={EntryLine}
      text={rowText}
      searchLabel={t('github-owner.entries.search')}
      sorts={sorts}
      filters={filters}
      // the address is the query of the read. Without a list the hub read there is no number
      ready={ready !== null && ready.page.total !== null}
      hasMore={ready !== null && ready.page.next !== null}
      loading={ready !== null && ready.more}
      {...(ready !== null && { onLoadMore: () => loadMore(ready) })}
      failed={ready !== null && ready.failed}
      intro={
        ready !== null && (
          <>
            {ready.old !== null && failure('github-owner.entries.old', ready.old)}
            <Intro page={ready.page} filtered={repo !== '' || branch !== '' || (page !== 'ignored' && state !== '')} />
          </>
        )
      }
      empty={
        status.kind === 'error' ? (
          failure('github-owner.entries.failed', status.code)
        ) : status.kind === 'none' ? (
          <p className="text-sm text-gray-600" data-testid="github-owner.entries.no-repo">
            {t('github-owner.entries.no-repo', { repo: status.repo, owner })}
          </p>
        ) : (
          <p className="text-sm text-gray-600" data-testid="github-owner.entries.empty">
            {t(
              ready === null
                ? 'github-owner.entries.loading'
                : ready.page.total !== null
                  ? 'github-owner.entries.empty'
                  : asked(ready.page.repos).every((item) => keepsNone(Object.values(item.lists)))
                    ? 'github-owner.entries.no-list'
                    : 'github-owner.ignored.unknown',
            )}
          </p>
        )
      }
      testId="github-owner.entries"
    />
  );
}

export const TestsScreen = () => <Entries page="test-results" />;
export const EndpointsScreen = () => <Entries page="response-times" />;
export const IgnoredScreen = () => <Entries page="ignored" />;
