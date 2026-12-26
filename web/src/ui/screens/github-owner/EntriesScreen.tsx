// The rows behind the figures of a GitHub owner's overview page (ADR-2895): `/github/:owner/tests`, `.../endpoints` and
// `.../ignored` (the ignored ones of both lists), each the shared sub-page shell (`FullListPage`) with filters by
// repository, state and branch in the address. The hub filters, orders and pages (`GET /v1/orgs/{org}/github/{owner}/
// entries`), and says how many rows match; the page sorts and counts nothing. It names the repositories whose list is
// absent or not up to date, so a missing row is never read as "none".
import '../../../core/i18n/lazy/github-owner';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  type Entry,
  ENTRY_FILTERS,
  type EntryPage,
  type EntryQuery,
  LIST_BRANCHES,
  type ListFile,
  type ListName,
  loadEntries,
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
import { NoOwner, useAnyChange, useOrgs } from './OwnerScreen';
import { bareName, Expiry, ownerPath, TargetLabel, useCount, useResult, wordOf } from './parts';

type Item = Entry & { readonly org: string; readonly now: number };
type Status =
  | { readonly kind: 'loading' | 'none' }
  | { readonly kind: 'error'; readonly code: string }
  | {
      readonly kind: 'ready';
      readonly org: string;
      readonly page: EntryPage;
      readonly entries: readonly Entry[];
      readonly more: boolean;
    };

const STATE_TONE: Readonly<Record<Entry['state'], Tone>> = {
  red: 'bad',
  due: 'warn',
  fresh: 'good',
  ignored: 'neutral',
};

function EntryLine({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const result = useResult()(item);
  const time = (key: string, at: string | null, expires = false) =>
    at !== null && (
      <span className="inline-flex min-w-0 flex-wrap items-center gap-x-1">
        {t(key)} {expires ? <Expiry at={at} now={item.now} /> : <TimeLabel at={Date.parse(at)} now={item.now} />}
      </span>
    );
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="github-owner.entry" data-state={item.state}>
      <div className="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4">
        <span className="min-w-0 font-medium [overflow-wrap:anywhere]">{item.entry}</span>
        <span className="text-sm text-gray-600">{bareName(item.repo)}</span>
      </div>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700">
        <StateLabel label={t(`github-owner.entry.${item.state}`)} tone={STATE_TONE[item.state]} code={item.state} />
        {item.reason === null ? (
          <span>{result.text}</span>
        ) : (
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
        {(item.state === 'ignored' || item.target !== null) && <TargetLabel org={item.org} entry={item} />}
      </div>
    </div>
  );
}

/** The first page in the first of `orgs` that maintains a repository of `owner`, null when none does. */
async function first(context: TasksContext, orgs: readonly string[], owner: string, query: EntryQuery) {
  for (const org of orgs) {
    try {
      return { org, page: await loadEntries(context, org, owner, query) };
    } catch (error) {
      if (sendErrorCode(error) !== 'not_found') throw error;
    }
  }
  return null;
}

/** The rows of `query`, read again on a live frame, and the pages after them on request. An answer of a query the page
 *  left is dropped. */
function useEntries(owner: string, orgs: string | null, query: EntryQuery) {
  const { app } = useAppEnv();
  const changes = useAnyChange(orgs);
  const [status, setStatus] = useState<Status>({ kind: 'loading' });
  const generation = useRef(0);
  // the read whose first page the rows shown come from: while a newer one is on its way, the rows and their cursor are
  // of the old filter or an older frame, and no further page is read for them
  const listed = useRef(0);
  const { list, repo, branch, state } = query;
  useEffect(() => {
    if (orgs === null) return;
    const mine = (generation.current += 1);
    first(app.tasks, orgs === '' ? [] : orgs.split(' '), owner, { list, repo, branch, state }).then(
      (found) => {
        if (generation.current !== mine) return;
        listed.current = mine;
        setStatus(
          found === null
            ? { kind: 'none' }
            : { kind: 'ready', org: found.org, page: found.page, entries: found.page.entries, more: false },
        );
      },
      (error: unknown) => {
        if (generation.current === mine) setStatus({ kind: 'error', code: sendErrorCode(error) });
      },
    );
  }, [app, owner, orgs, list, repo, branch, state, changes]);
  const loadMore = useCallback(() => {
    if (status.kind !== 'ready' || status.more || status.page.next === null) return;
    if (listed.current !== generation.current) return;
    const mine = generation.current;
    const { org, page, entries } = status;
    setStatus({ ...status, more: true });
    loadEntries(app.tasks, org, owner, { list, repo, branch, state, after: page.next! }).then(
      (next) => {
        if (generation.current !== mine) return;
        setStatus({ kind: 'ready', org, page: next, entries: [...entries, ...next.entries], more: false });
      },
      (error: unknown) => {
        if (generation.current === mine) setStatus({ kind: 'error', code: sendErrorCode(error) });
      },
    );
  }, [app, owner, list, repo, branch, state, status]);
  return { status, loadMore };
}

/** How many rows match while not every one is loaded, and which repositories have no list or none that is up to date. */
function Intro({ page }: { readonly page: EntryPage }) {
  const { t } = useI18n();
  const count = useCount();
  const names = (wanted: (files: readonly ListFile[], old: boolean) => boolean) =>
    page.repos
      .filter((repo) => wanted(Object.values(repo.lists), repo.problem !== null))
      .map((repo) => bareName(repo.repo))
      .join(', ');
  // a repository has no data only while the hub holds no row of any list asked for; with rows of one of them, a list
  // that is not up to date makes it old, and one it does not keep changes nothing
  const absent = (files: readonly ListFile[]) => files.every((file) => file.counts === null);
  const unread = names(absent);
  const stale = names(
    (files, old) => !absent(files) && (old || files.some((file) => file.state !== 'current' && file.state !== 'none')),
  );
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm text-gray-700">
      {/* with every row loaded the list names its number itself */}
      {page.total !== null && page.next !== null && (
        <p role="status" data-testid="github-owner.entries.total" data-total={page.total}>
          {count('github-owner.entries.total', page.total, true).replace('{branch}', page.branch)}
        </p>
      )}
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
  const { t, error } = useI18n();
  const [repo] = useQueryParam('repo');
  const [state] = useQueryParam('state');
  const [branch] = useQueryParam('branch');
  const [wanted] = useQueryParam('org');
  const known = useOrgs();
  // the organization the figure is of comes with its link; an address without one, or with another, asks each
  const orgs = known !== null && known.split(' ').includes(wanted) ? wanted : known;
  const { status, loadMore } = useEntries(owner, orgs, {
    list: page === 'ignored' ? undefined : page,
    repo: orUndefined(repo),
    branch: orUndefined(branch),
    state: page === 'ignored' ? 'ignored' : orUndefined(state),
  });
  const ready = status.kind === 'ready' ? status : null;
  const repos = ready?.page.repos;
  const filters = useMemo<FilterDef[]>(
    () => [
      {
        key: 'repo',
        label: t('github-owner.filter.repo'),
        options: (repos ?? []).map((item) => ({ value: bareName(item.repo), label: bareName(item.repo) })),
      },
      ...(page === 'ignored'
        ? []
        : [
            {
              key: 'state',
              label: t('github-owner.filter.state'),
              options: ENTRY_FILTERS.filter((name) => name !== 'slow' || page !== TESTS).map((name) => ({
                value: name,
                label: t(`github-owner.entry.${wordOf(name, page)}`),
              })),
            },
          ]),
      {
        key: 'branch',
        label: t('github-owner.filter.branch'),
        // the lists of a branch stand alone: without a choice the hub answers develop, never both
        all: 'develop',
        options: LIST_BRANCHES.filter((name) => name !== 'develop').map((name) => ({ value: name, label: name })),
      },
    ],
    [t, repos, page],
  );
  const items = useMemo<Item[]>(
    () =>
      ready === null
        ? []
        : ready.entries.map((entry) => ({ ...entry, org: ready.org, now: Date.parse(ready.page.now) })),
    [ready],
  );
  if (status.kind === 'none') return <NoOwner owner={owner} />;
  const title = page === 'ignored' ? 'ignored' : page === TESTS ? 'tests' : 'times';
  return (
    <FullListPage<Item>
      title={t(`github-owner.entries.${title}`, { owner })}
      back={{ to: ownerPath(owner), label: t('github-owner.entries.back', { owner }) }}
      listId="github-owner.entries"
      items={items}
      getKey={(item) => `${item.repo} ${item.list} ${item.entry}`}
      Row={EntryLine}
      filters={filters}
      // the hub filtered already: the address is the query of the read
      matches={() => true}
      ready={ready !== null}
      hasMore={ready !== null && ready.page.next !== null}
      loading={ready !== null && ready.more}
      onLoadMore={loadMore}
      intro={ready !== null && <Intro page={ready.page} />}
      empty={
        status.kind === 'error' ? (
          <p
            role="alert"
            className="text-sm text-red-800"
            data-testid="github-owner.entries.failed"
            data-code={status.code}
          >
            {t('github-owner.entries.failed', { error: error(status.code).title })}
          </p>
        ) : (
          <p className="text-sm text-gray-600" data-testid="github-owner.entries.empty">
            {t(
              ready === null
                ? 'github-owner.entries.loading'
                : ready.page.total === null
                  ? 'github-owner.ignored.unknown'
                  : 'github-owner.entries.empty',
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
