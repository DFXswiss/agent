// Every task that took part in a pull request (PR-LIST-OPEN; calm pages C4), each with its person: the list the part
// "Responsible" shows the first ten of (`Responsible.tsx`), on the sub-page of the pull request
// (`/github/:owner/:repo/pull/:number/all?list=tasks&org=`), of every workgroup of the organization the user reads, or
// with `without=` of all but that one, whose own list (`InvolvedAll.tsx`) names its tasks with what they did.
//
// The same rows, read page by page while the reader scrolls: the task that took part last first, or the other way round
// (`?sort=oldest`). Both orders are the hub's over every task it reads for the total, never the browser's over the pages
// read so far; an order by title or person there is none, for the hub holds both only sealed. The search looks through
// the pages read, over the number and the title. While the browser holds no key of the organization yet the page says so
// and reads nothing.
import '../../core/i18n/lazy/pulls';
import { useMemo } from 'react';
import { SORT_KEY } from '../../core/calm/query';
import { type PullRef, pullKey, pullLabel } from '../../core/pulls/address';
import { deepLinkPath, WITHOUT_KEY } from '../../core/pulls/deeplink';
import { type OthersPage, readOthers, type ResponsibleTask } from '../../core/pulls/responsible';
import { isUuid } from '../../core/records/model';
import { orgEntry } from '../../core/store/slices/orgs';
import { FullListPage, type SortDef } from '../calm/FullListPage';
import { asGiven } from '../calm/orders';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { useAppEnv } from '../shell/context';
import { InvolvedNotes } from './Involved';
import { taskAttributes, taskKey, TaskRow } from './Responsible';

export function OthersAll({ pull }: { readonly pull: PullRef }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [org] = useQueryParam('org');
  const [without] = useQueryParam(WITHOUT_KEY);
  const oldest = useQueryParam(SORT_KEY)[0] === 'oldest';
  const known = isUuid(org) && (without === '' || isUuid(without));
  // the verified log names the workgroups and their keys open the rows: a new one may open further rows
  const held = useStore((state) => {
    const entry = orgEntry(state.orgs, org);
    return !known || entry.log === null ? 0 : entry.keys.size;
  }, app.store);
  const on = held > 0;
  const read = useHubPages<OthersPage>(
    `tasks ${org} ${without} ${pullKey(pull)} ${held} ${oldest}`,
    on ? (before) => readOthers(app.tasks, org, pull, without === '' ? null : without, before, oldest) : null,
  );
  const { pages } = read;
  const items = useMemo(() => {
    const rows = pages.flatMap(({ tasks }) => tasks);
    // with the oldest first a task that took part again between two pages stands on both: its place is the later one
    const place = new Map(rows.map(({ taskId }, index) => [taskId, index]));
    return rows.filter(({ taskId }, index) => place.get(taskId) === index);
  }, [pages]);
  // the rows come in the order chosen
  const sorts = useMemo<readonly SortDef<ResponsibleTask>[]>(
    () => [
      { id: 'newest', label: t('calm.list.sort.newest'), compare: asGiven },
      { id: 'oldest', label: t('calm.list.sort.oldest'), compare: asGiven },
    ],
    [t],
  );
  const notes = {
    unverified: pages.reduce((sum, page) => sum + page.unverified, 0),
    truncated: pages.some((page) => page.truncated),
  };
  const name = pullLabel(pull);
  return (
    <FullListPage<ResponsibleTask>
      title={t(without === '' ? 'pulls.responsible.list' : 'pulls.responsible.list.others', { name })}
      back={{ to: deepLinkPath(pull), label: t('pulls.deeplink.all.back', { name }) }}
      listId="pulls.deeplink"
      items={items}
      getKey={taskKey}
      Row={TaskRow}
      rowAttributes={taskAttributes}
      text={(task) => `${task.number === null ? '' : `#${task.number} `}${task.title ?? ''}`}
      searchLabel={t('pulls.involved.all.search')}
      searchPlaceholder={t('pulls.involved.all.search')}
      sorts={sorts}
      ready={read.status === 'ready'}
      hasMore={read.hasMore}
      // the oldest epochs are left out, which the notes say
      incomplete={notes.truncated}
      loading={read.loading}
      failed={read.failed}
      onLoadMore={read.loadMore}
      intro={<InvolvedNotes found={notes} />}
      testId="pulls.responsible.all"
      empty={
        <ListState
          on
          read={on ? read : { status: 'ready', code: null }}
          words={{
            loading: 'pulls.involved.loading',
            failed: 'pulls.involved.all.failed',
            none:
              known && !on
                ? 'pulls.responsible.list.locked'
                : pages[0]?.older === true
                  ? 'pulls.involved.older'
                  : 'pulls.responsible.list.none',
          }}
          testId="pulls.responsible.all"
        />
      }
    />
  );
}
