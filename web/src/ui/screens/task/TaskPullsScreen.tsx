// The full list of the pull requests linked to a task (06-web.md section 5.6; calm pages C4): route
// `/o/:org/t/:task/pulls/linked`, the sub-page of the task page, whose tab "Pull requests" shows the ten newest and
// "Show all" to here (`ui/pulls/LinkList.tsx`). Every link of the task with the same rows, read from the hub in
// pages while scrolling, newest first (the order of the hub) or oldest first, with a search over `owner/name#n`. A failed
// first read is said instead of the list, a failed later one above it, both with "Try again". The one number of the page
// is the total the hub stores of the task's links (contracts/changes/PULLS-LINK-STATES.md); without one, or while it is
// behind the rows the page holds already, there is none.
import { useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import { pullLabel } from '../../../core/pulls/address';
import { LINK_PAGE } from '../../../core/pulls/queries';
import { storedTotal } from '../../../core/pulls/state';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import {
  type LinkEntry,
  LinkError,
  linkKey,
  linkPaging,
  LinkRow,
  LinkState,
  PULLS_MAX_ROWS,
} from '../../pulls/LinkList';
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
  const { t, locale } = useI18n();
  const { org_id: org, wg_id: wg, task_id: id } = row;
  const task = useTaskWords(row);
  const { state, userId } = useOrgView(org);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, wg);
  const query = useMemo(() => ({ task: id, limit: LINK_PAGE }), [id]);
  const links = useLinkQuery(org, wg, query);
  const { list, items } = links;
  const stored = storedTotal(list);
  const failed = list.status === 'error' && items.length > 0;
  const entries = useMemo(
    () => items.map((link): LinkEntry => ({ org, link, writer, showTask: false })),
    [items, org, writer],
  );
  const sorts = useListSorts(entries, linkKey, { given: 'newest', back: true }, linkPaging(links));
  return (
    <FullListPage<LinkEntry>
      title={t('pulls.task.all.title', { task })}
      back={{
        to: `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(id)}?tab=pulls`,
        label: t('watching.page.back'),
      }}
      {...((stored !== null || failed) && {
        intro: (
          <>
            {stored !== null && (
              <p className="text-sm text-gray-700" data-testid="task.pulls.page.total" data-total={stored}>
                {t('pulls.list.total', { count: formatNumber(stored, locale) })}
              </p>
            )}
            {failed && <LinkError links={links} />}
          </>
        ),
      })}
      searchLabel={t('pulls.all.search')}
      searchPlaceholder={t('pulls.all.search')}
      text={searchText}
      sorts={sorts}
      // the hub's stored total is the one number of the page, never that of the loaded rows (E-101)
      uncounted
      listId="task.pulls"
      items={entries}
      getKey={linkKey}
      Row={LinkRow}
      tableHead={<PullHead />}
      same={sameValue}
      ready={list.status === 'ready' || items.length > 0}
      empty={<LinkState links={links} empty={t('pulls.empty.task')} />}
      maxRows={PULLS_MAX_ROWS}
      hasMore={list.nextCursor !== null}
      loading={list.status === 'loading'}
      failed={list.status === 'error'}
      onLoadMore={links.more}
      testId="task.pulls.page"
    />
  );
}

export function TaskPullsScreen() {
  return <TaskOfPage testId="task.pulls.page">{(row) => <TaskPullsPage key={row.task_id} row={row} />}</TaskOfPage>;
}
