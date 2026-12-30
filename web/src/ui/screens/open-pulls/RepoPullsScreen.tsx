// The open pull requests of one repository of the organization's open pull request overview (owner decision of
// 2026-12-19 on the one entry "Pull Requests"): `/o/:org/pulls/repos/:owner/:name`, the page a selected repository
// opens inside the Agent - a full-list sub-page in the shared shell (C4): the way back, the heading, the search over
// number, title and author, the orders, the filter "Responsible person" of the shell's filter bar (C5) and the shared
// windowed list.
//
// - Its rows are exactly the pull requests the count of the landing page counts (drafts, every author and base,
//   release pull requests, with or without a task, also the ones the reader ignores; with a person only that person's),
//   newest number first, as the hub answers them in pages of 50 (`GET /v1/orgs/{org}/pulls/open-list`); the count
//   stands in the intro, a dash while the hub holds no current read, and then there is no row.
// - The end of the windowed list reads the next page, and only that one: its rows follow the ones on screen. How many
//   pages are loaded stands in the address (`?pages=<n>`), so a reload, a link and the browser's back show the same
//   rows, and a live frame, "Reload" or the 20 s fallback reads the same pages again, one after the other in one read
//   of the shared one-read-at-a-time hook of the landing page (`useOrgRead`): the pages the person asked for, never
//   more (at most `MAX_PAGES`).
// - The way back leads to the landing page with the chosen person. Each number leads to the pull request on GitHub, a link
//   the person follows; the page itself reads only the Agent API.
// - While the feature `pulls_one_page` is on this address leads to `/o/:org/pulls/open?orepo=<owner/name>` with the
//   chosen person, age, workgroup, order and search text (ADR-1516 section 15): one list of open pull requests with one
//   row design, ordered by the hub.
// - A repository the overview does not count is the hub's `not_found`: the page says so and shows no row.
import '../../../core/i18n/lazy/repos';
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { Navigate, useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { loadOpenList, type OpenList, type OpenPull } from '../../../core/repos/openCounts';
import type { TasksContext } from '../../../core/tasks/pull';
import { pullsOnePageOn } from '../../../core/work/features';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { ReadState } from '../../calm/ReadState';
import { TimeLabel } from '../../calm/TimeLabel';
import { addressWith, SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { openPullsPath, repoPullsPath, usePersonFilter, useOrgRead } from './OpenPullsScreen';
import { useNamedChoices, usePersonChoice, useWgChoice } from './filters';

/** The key of the address that holds how many pages of 50 are loaded. */
export const PAGES_KEY = 'pages';
/** The most pages the page loads (1,000 pull requests): beyond them the list reads no further. */
export const MAX_PAGES = 20;
/** The rows of one page of the hub (`agent_hub.pulls.overview.OPEN_LIST_MAX`). */
const OPEN_LIST_PAGE = 50;
const BADGE = 'rounded bg-gray-100 px-1.5 py-0.5 text-xs font-medium text-gray-700';

/** The number of pages the address names: 1 for none or a malformed value, at most `MAX_PAGES`. */
function pagesOf(value: string): number {
  return /^[1-9][0-9]{0,2}$/.test(value) ? Math.min(Number(value), MAX_PAGES) : 1;
}

/** One pull request of the list with its repository (the link of its number). */
interface Row extends OpenPull {
  readonly repo: string;
}

/** The pages `pages` of the open pull requests of `repo`, read one after the other from the first - or, with the
 *  answer `held` of the pages before, only the ones that follow it -, each page after the last number of the one
 *  before: the rows of every page and the count and `next` of the last one read. A page
 *  whose count the hub no longer holds (its read failed or went stale between two pages) ends the read with that
 *  answer and no row: never rows beside a dash. */
async function readPages(
  tasks: TasksContext,
  org: string,
  repo: string,
  pages: number,
  person: string | null,
  wg: string | null,
  held: OpenList | null,
): Promise<OpenList> {
  let answer = held ?? (await loadOpenList(tasks, org, repo, null, person, null, wg));
  const pulls = [...answer.pulls];
  const first = Math.max(1, Math.ceil(pulls.length / OPEN_LIST_PAGE));
  for (let page = first; page < pages && answer.next !== null; page += 1) {
    answer = await loadOpenList(tasks, org, repo, answer.next, person, null, wg);
    if (answer.open === null) return { ...answer, pulls: [] };
    pulls.push(...answer.pulls);
  }
  return { ...answer, pulls };
}

function OpenPullRow({ item }: RowProps<Row>) {
  const { t } = useI18n();
  return (
    <div
      className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-3 gap-y-1"
      data-testid="open-pulls.repo.row"
      data-number={item.number}
    >
      <a
        href={`https://github.com/${item.repo}/pull/${item.number}`}
        target="_blank"
        rel="noopener noreferrer"
        className="shrink-0 font-medium tabular-nums text-blue-800 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
        aria-label={t('repos.open.repo.pull', { number: String(item.number), title: item.title })}
        data-testid="open-pulls.repo.number"
      >
        #{item.number}
      </a>
      <span
        className="min-w-0 flex-1 text-sm text-gray-900 [overflow-wrap:anywhere]"
        data-testid="open-pulls.repo.pull-title"
      >
        {item.title}
      </span>
      <span className="flex min-w-0 flex-wrap items-center gap-2 text-xs text-gray-600">
        {item.draft && (
          <span className={BADGE} data-testid="open-pulls.repo.draft">
            {t('repos.open.repo.draft')}
          </span>
        )}
        {item.release && (
          <span className={BADGE} data-testid="open-pulls.repo.release">
            {t('repos.open.repo.release')}
          </span>
        )}
        {item.ignored && (
          <span className={BADGE} data-testid="open-pulls.repo.ignored">
            {t('repos.open.repo.ignored')}
          </span>
        )}
        {item.author !== null && <span data-testid="open-pulls.repo.author">{item.author}</span>}
        {item.base !== null && (
          <span data-testid="open-pulls.repo.base">{t('repos.open.repo.base', { base: item.base })}</span>
        )}
        {item.updatedAt !== null && <TimeLabel at={Date.parse(item.updatedAt)} testId="open-pulls.repo.updated" />}
      </span>
    </div>
  );
}

const updated = (row: Row): number => (row.updatedAt === null ? 0 : Date.parse(row.updatedAt));

/** The page while the one page is off; with it on the list of every open pull request filtered to this repository, whose
 *  rows, order and total are the hub's (module comment). */
export function RepoPullsScreen() {
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  const { app } = useAppEnv();
  const { person, age, wg } = useNamedChoices();
  const [sort] = useQueryParam(SORT_KEY);
  const [text] = useQueryParam(SEARCH_KEY);
  if (!useStore(pullsOnePageOn, app.store)) return <RepoPulls />;
  // the route names an owner, so the repository always has an address; the workgroup a person's list holds stays, as do
  // the search text and the order, whose "last change" has another name there
  const to = repoPullsPath(org, `${owner}/${name}`, person, age, wg, true)!;
  const kept = { [SORT_KEY]: sort === 'updated' ? 'changed' : sort, [SEARCH_KEY]: text };
  return <Navigate to={addressWith(to, kept)} replace />;
}

function RepoPulls() {
  const { t, locale } = useI18n();
  const { org, owner, name } = useParams() as { readonly org: string; readonly owner: string; readonly name: string };
  const repo = `${owner}/${name}`;
  // no age: its filter belongs to the one page (ADR-1516 section 11), and this page shows only without that one
  const { person, ready } = usePersonChoice();
  // the workgroup the link named: the list of a person is the one of their tasks in it
  const chosenWg = useWgChoice();
  const wg = person === null ? null : chosenWg;
  const named = useNamedChoices();
  const [pagesValue, setPages] = useQueryParam(PAGES_KEY);
  const [sortValue] = useQueryParam(SORT_KEY);
  // an order other than the hub's (newest number first) sorts the whole list, never the newest loaded pages: it reads
  // every page up to `MAX_PAGES`, as the workgroup's full list does for "Oldest first"
  const whole = sortValue === 'oldest' || sortValue === 'updated';
  const pages = whole ? MAX_PAGES : pagesOf(pagesValue);
  const load = useCallback(
    (tasks: TasksContext, held: OpenList | null) => readPages(tasks, org, repo, pages, person, wg, held),
    [org, repo, pages, person, wg],
  );
  // the read is the repository's and the person's: a further page keeps the rows on screen (a focus that waits at the
  // end goes on to the first new row, any other stays) and is read alone; the newest `load` names the pages
  const key = `${repo}\n${person ?? ''}\n${wg ?? ''}`;
  const read = useOrgRead<OpenList>(org, key, ready ? load : null, (held) => {
    return held.next !== null && held.pulls.length < pages * OPEN_LIST_PAGE;
  });
  const { reload, further } = read;
  const asked = useRef(pages);
  useEffect(() => {
    const before = asked.current;
    if (before === pages) return;
    asked.current = pages;
    if (pages > before) further();
    else reload();
  }, [pages, reload, further]);
  const answer = read.answer;
  // further pages are on their way, or failed, while the rows read are fewer than the pages asked for and the hub has
  // more
  const next = answer !== null && answer.next !== null;
  const short = next && answer.pulls.length < pages * OPEN_LIST_PAGE;
  const failed = short && read.error !== null;
  const loading = short && !failed;
  const items = useMemo(
    (): readonly Row[] => (answer === null ? [] : answer.pulls.map((pull) => ({ ...pull, repo: answer.repo }))),
    [answer],
  );
  const filter = usePersonFilter(org);
  const filters = useMemo(() => [filter], [filter]);
  const sorts = useMemo(
    (): SortDef<Row>[] => [
      { id: 'newest', label: t('repos.open.repo.sort.newest'), compare: (a, b) => b.number - a.number },
      { id: 'oldest', label: t('repos.open.repo.sort.oldest'), compare: (a, b) => a.number - b.number },
      { id: 'updated', label: t('repos.open.repo.sort.updated'), compare: (a, b) => updated(b) - updated(a) },
    ],
    [t],
  );
  const more = next && (pages < MAX_PAGES || short);
  // the most pages are read and the hub has more: the rows are the newest `MAX_PAGES` pages, and the page says so
  // (the shell's partial list: no count of the whole, and the list reads no further)
  const capped = next && !more;
  return (
    <FullListPage<Row>
      title={t('repos.open.repo.title', { repo })}
      back={{ to: openPullsPath(org, named.person, named.age, named.wg), label: t('repos.open.back') }}
      // the list of the open pull requests, whose place this page takes while the one page is off
      listId="open-pulls.every"
      items={items}
      getKey={(item) => String(item.number)}
      Row={OpenPullRow}
      rowAttributes={(item) => ({ 'data-number': String(item.number) })}
      text={(item) => `#${item.number} ${item.title} ${item.author ?? ''}`}
      searchLabel={t('repos.open.repo.search')}
      sorts={sorts}
      filters={filters}
      filteredByHub
      // the hub's stored count in the intro is the one number of the page
      uncounted
      intro={
        <>
          {answer !== null && (
            <p className="text-sm text-gray-700" data-testid="open-pulls.repo.open">
              {t('repos.open.repo.count')}:{' '}
              <span className="font-bold tabular-nums">
                {answer.open === null ? t('repos.ci.absent') : formatNumber(answer.open, locale)}
              </span>
            </p>
          )}
          {answer !== null && capped && (
            <p className="text-sm text-gray-600" data-testid="open-pulls.repo.capped">
              {t('repos.open.repo.capped')}
            </p>
          )}
        </>
      }
      // an order of the whole list waits for every page: never a sorted part that looks like the whole
      ready={answer !== null && !(whole && short)}
      hasMore={next}
      loading={loading}
      failed={failed}
      {...(more && {
        onLoadMore: () => {
          // the list asks for no page while one is read (`loading`)
          if (failed) further();
          // the list also asks from an effect (the focus on its last row), where React allows no synchronous update
          else setPages(String(pages + 1), 'effect');
        },
      })}
      empty={
        answer === null || (whole && short) ? (
          <ReadState
            read={answer === null ? read : { ...read, answer: null }}
            failed="repos.open.failed"
            loading="repos.open.loading"
            testId="open-pulls.repo"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="open-pulls.repo.empty">
            {answer.open === null ? t('repos.open.repo.uncounted') : t('repos.open.repo.none')}
          </p>
        )
      }
      testId="open-pulls.repo"
    />
  );
}
