// The full list of the links of a task (ADR-455 section 4; calm pages C4): route `/o/:org/t/:task/links`, the sub-page
// of the task page, whose fields panel shows the newest ten links and "Show all {n}" to here (`TaskLinks.tsx`). Every
// link the hub answers to this reader, newest first, read in pages of 100 as the list is scrolled, each as the row of
// the task page with the other task's number and title and, for a writer, "Remove". A removal reads the range loaded so
// far again. A link reads its other task when it is shown; while a search is on, the other tasks of every loaded link
// are read as well (at most 8 at a time), so the search covers what each row says; a link whose task or whose title
// could not be read just now stays in the search, with the failure and "Read again" above the list. The titles are read
// on, some pages at a time, while one is missing. A failed read of a further page is said above the list with "Read
// again", a failed first read instead of the list. "Add link" stays on the task page.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { refuse } from '../../../core/org/batch';
import type { ListPage } from '../../../core/org/pages';
import { selectTaskRows } from '../../../core/attention/view';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { titleUnread } from '../../../core/tasks/list';
import { LINKS_READ, linkSide, loadLinks, otherTask, type TaskLink } from '../../../core/tasks/links';
import { FullListPage } from '../../calm/FullListPage';
import { useQueryParam } from '../../calm/useQuery';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { usePagedList } from '../members/usePagedList';
import { useOrgView } from '../tasks/hooks';
import {
  linkAttributes,
  type LinkItem,
  linkKey,
  type LinkedRead,
  LinkRow,
  readLinkedTask,
  sameLink,
  useLinkTitles,
  useRemoveLink,
  useTaskNames,
} from './TaskLinks';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/watching';

const linkId = (link: TaskLink): string => link.link_id;
const NO_LINKS: readonly TaskLink[] = [];
const NO_ANSWERS: ReadonlyMap<string, LinkedRead> = new Map();

function LinksPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const read = useCallback(
    async (before: string | null): Promise<ListPage<TaskLink>> => {
      const page = await loadLinks(app.tasks, row.task_id, LINKS_READ, before);
      if (!page.supported) refuse('ticketing_unsupported');
      return { rows: [...page.links], nextBefore: page.next, truncated: false };
    },
    [app, row.task_id],
  );
  const list = usePagedList(read, linkId, round);
  const links = list.rows ?? NO_LINKS;
  const [attempt, setAttempt] = useState(0);
  const { removing, code, remove } = useRemoveLink(row.task_id, again);
  const [query] = useQueryParam(SEARCH_KEY);
  const [sort] = useQueryParam(SORT_KEY);
  // the search and the order by name need the title of every link
  const searching = query.trim() !== '' || sort === 'name';
  const titlesFailed = useLinkTitles(links, attempt, searching);
  // what came of these reads by task: until its title is known or refused for good, a link stays in the search, which
  // cannot say yet that it does not match
  const [answers, setAnswers] = useState<ReadonlyMap<string, LinkedRead>>(NO_ANSWERS);
  useEffect(() => {
    if (!searching) return;
    let live = true;
    for (const link of links) {
      const other = otherTask(link);
      void readLinkedTask(app, other).then((answer) => {
        if (live) setAnswers((known) => (known.get(other) === answer ? known : new Map(known).set(other, answer)));
      });
    }
    return () => {
      live = false;
    };
  }, [app, searching, links, attempt]);
  const others = useMemo(() => links.map(otherTask), [links]);
  const rows = useStore(
    useMemo(() => selectTaskRows(others), [others]),
    app.store,
  );
  const name = useTaskNames(row.org_id, rows, false);
  const named = useMemo(() => new Map(rows.map((other) => [other.task_id, other])), [rows]);
  // a known task whose title is an event that is not read yet: the search cannot say either that it does not match
  // (one string, the same while nothing of it changed)
  const untitled = useStore(
    useCallback(
      (state: StoreState) =>
        rows
          .filter((other) => titleUnread(state, other))
          .map((other) => other.task_id)
          .join(' '),
      [rows],
    ),
    app.store,
  );
  const untitledTasks = useMemo(() => new Set(untitled.split(' ')), [untitled]);
  // a task that another read brought meanwhile is known, whatever came of the read here; its title is read on its own
  const answerOf = (task: string): LinkedRead | undefined => {
    const other = named.get(task);
    if (other === undefined) return answers.get(task);
    if (!untitledTasks.has(task)) return 'known';
    const refused = titlesFailed.get(other.wg_id);
    return refused === undefined ? undefined : { code: refused };
  };
  const unread = (link: TaskLink): boolean => {
    const answer = answerOf(otherTask(link));
    return answer !== 'known' && answer !== 'refused';
  };
  const failed = searching ? others.map(answerOf).find((answer) => typeof answer === 'object') : undefined;
  const items = links.map((link): LinkItem => ({
    link,
    org: row.org_id,
    writer,
    removing,
    onRemove: (id) => void remove(id),
  }));
  const titleOf = ({ link }: LinkItem): string => {
    const other = named.get(otherTask(link));
    return other === undefined ? '' : name(other);
  };
  const sorts = useListSorts(items, linkKey, { given: 'newest', back: true, name: titleOf }, list.paging);
  const failedFirst = list.rows === null && list.code !== null;
  const retry = list.paging.failed ? list.paging.loadMore : again;
  return (
    <FullListPage<LinkItem>
      title={t('ticketing.links.page.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`,
        label: t('watching.page.back'),
      }}
      searchLabel={t('ticketing.links.page.search')}
      searchPlaceholder={t('ticketing.links.page.search')}
      sorts={sorts}
      listId="task.links"
      items={items}
      getKey={linkKey}
      Row={LinkRow}
      same={sameLink}
      rowAttributes={linkAttributes}
      // the search covers what the row says: how the tasks are linked and the other task's number and title; a link
      // whose task is not read yet matches every search (`held` would put all of them into the document at once)
      text={(item) => {
        const other = named.get(otherTask(item.link));
        const side = t(`ticketing.link.${linkSide(item.link)}`);
        const says = `${side} ${other === undefined ? t('ticketing.links.unknown') : name(other)}`;
        return unread(item.link) ? `${says} ${query}` : says;
      }}
      ready={list.rows !== null}
      hasMore={list.more}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="task.links.page"
      {...(((!failedFirst && list.code !== null) || code !== null || failed !== undefined) && {
        intro: (
          <>
            {!failedFirst && list.code !== null && (
              <FailedRead
                textKey="ticketing.links.load-failed"
                code={list.code}
                retry={retry}
                testId="task.links.page.more-failed"
              />
            )}
            {failed !== undefined && (
              <FailedRead
                textKey="ticketing.links.page.titles-failed"
                code={failed.code}
                retry={() => setAttempt((value) => value + 1)}
                testId="task.links.page.titles-failed"
              />
            )}
            {code !== null && (
              <p className="text-sm text-red-800" role="alert" data-testid="task.links.remove-error" data-code={code}>
                {t('ticketing.links.remove-failed', { reason: error(code).title })}
              </p>
            )}
          </>
        ),
      })}
      empty={
        list.code === 'ticketing_unsupported' ? (
          <p className="text-sm text-gray-700" data-testid="task.links.page.unsupported">
            {t('ticketing.links.unsupported')}
          </p>
        ) : failedFirst ? (
          <FailedRead
            textKey="ticketing.links.load-failed"
            code={list.code!}
            retry={again}
            testId="task.links.page.failed"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="task.links.page.empty">
            {t(list.rows === null ? 'ticketing.links.loading' : 'ticketing.links.empty')}
          </p>
        )
      }
    />
  );
}

export function LinksScreen() {
  return <TaskOfPage testId="task.links.page">{(row) => <LinksPage key={row.task_id} row={row} />}</TaskOfPage>;
}
