// The full list of the pull requests linked to a task (06-web.md section 5.6; calm pages C4): route
// `/o/:org/t/:task/pulls/linked`, the sub-page of the task page, whose tab "Pull requests" shows the ten newest and
// "Show all {n}" to here (`ui/pulls/LinkList.tsx`). Every link of the task with the same rows, read from the hub in
// pages while scrolling, newest first or oldest first, with a search over `owner/name#n`. A failed first read is said
// instead of the list, a failed later one above it, both with "Try again".
import { useMemo } from 'react';
import { pullLabel } from '../../../core/pulls/address';
import { LINK_PAGE } from '../../../core/pulls/queries';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import { type LinkEntry, LinkError, linkKey, LinkRow, LinkState, PULLS_MAX_ROWS } from '../../pulls/LinkList';
import { PullHead } from '../../pulls/PullRow';
import { useLinkQuery } from '../../pulls/useLinkQuery';
import { sameValue } from '../members/lists';
import { useOrgView } from '../tasks/hooks';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { TaskOfPage } from './work/TaskOfPage';

/** What the search matches: the pull request's address (a link without details has none). */
const searchText = ({ link }: LinkEntry): string => (link.pull === null ? '' : pullLabel(link.pull));

function TaskPullsPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const { org_id: org, wg_id: wg, task_id: id } = row;
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(org);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, wg);
  const query = useMemo(() => ({ task: id, limit: LINK_PAGE }), [id]);
  const links = useLinkQuery(org, wg, query);
  const { list, items } = links;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: false })),
    [items, org, writer],
  );
  const paging = {
    hasMore: list.nextCursor !== null,
    loading: list.status === 'loading',
    failed: list.status === 'error',
    loadMore: links.more,
  };
  const sorts = useListSorts(entries, linkKey, { given: 'newest', back: true }, paging);
  return (
    <FullListPage<LinkEntry>
      title={t('pulls.task.all.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(id)}?tab=pulls`,
        label: t('watching.page.back'),
      }}
      {...(list.status === 'error' && items.length > 0 && { intro: <LinkError links={links} /> })}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      text={searchText}
      sorts={sorts}
      listId="task.pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      ready={list.status === 'ready' || items.length > 0}
      empty={<LinkState links={links} empty={t('pulls.empty.task')} />}
      maxRows={PULLS_MAX_ROWS}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={links.more}
      testId="task.pulls.page"
    />
  );
}

export function TaskPullsScreen() {
  return <TaskOfPage testId="task.pulls.page">{(row) => <TaskPullsPage key={row.task_id} row={row} />}</TaskOfPage>;
}
