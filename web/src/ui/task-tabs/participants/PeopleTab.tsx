// Tab "People" of a task (the DFX Work design, the prototype's `pages/task.js` `peopleTab`): the people who take part
// in the task - who created it, its person (the ticket's assignee) and who started its sessions (each session's
// `triggered_by`, ADR-083) - one row per person with their name and their roles. The hub answers the list with the
// number of the people (`core/tasks/task-people.ts`); nothing is counted here, neither sessions per person nor the
// people (rule E-58). The tab reads and shows the first ten; "Show all {n}" leads to their list page
// (`screens/task/PeopleScreen.tsx`), which shows the same rows. The names come from the member directory (`usePeople`,
// "you" for oneself). The consumption per person is the tab "Costs" (rule E-61).
import { useCallback, useState } from 'react';
import { COUNTED_MAX, type ListPage } from '../../../core/org/pages';
import { loadTaskPeople, type TaskPerson } from '../../../core/tasks/task-people';
import { Card } from '../../calm/Card';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import type { TaskTabProps } from '../../registries/task-tabs';
import { type PagedList, usePagedList } from '../../screens/members/usePagedList';
import { FailedRead } from '../../screens/task/work/TaskOfPage';
import { useAppEnv } from '../../shell/context';
import { usePeople } from '../people';

const COLUMNS = 'grid min-w-0 grid-cols-1 gap-x-4 gap-y-1 md:grid-cols-2';

/** One row: the person as the hub names them, and their name. */
export interface PersonItem {
  readonly person: TaskPerson;
  readonly name: string;
}

export const personId = (person: TaskPerson): string => person.user;
export const personItemKey = (item: PersonItem): string => item.person.user;
export const personItemAttributes = (item: PersonItem): RowAttributes => ({
  'data-testid': 'task.people.row',
  'data-user': item.person.user,
});

/** The people of the task in pages of `limit`, read again when its person changed, a session came or the live channel
 *  is back; `item` is the row of a person. */
export function useTaskPeople(org: string, task: string, limit: number) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { me, name } = usePeople(org);
  const [total, setTotal] = useState<number | null>(null);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const live = useStore((state) => {
    const sessions = Object.values(state.tasks.sessions).filter((entry) => entry.row.task_id === task);
    return `${state.operations.round} ${state.tasks.tasks[task]?.assignee_id ?? ''} ${sessions.length}`;
  }, app.store);
  const read = useCallback(
    async (before: string | null): Promise<ListPage<TaskPerson>> => {
      const page = await loadTaskPeople(app.tasks, task, limit, before);
      setTotal(page.total);
      return { rows: [...page.people], nextBefore: page.next, truncated: false };
    },
    [app, task, limit],
  );
  const list = usePagedList(read, personId, `${live} ${round}`);
  const item = (person: TaskPerson): PersonItem => ({
    person,
    name: person.user === me ? t('task.chat.author.you') : name(person.user),
  });
  return { list, total, item, again };
}

export function PeopleHead() {
  const { t } = useI18n();
  return (
    <div className={`${COLUMNS} text-xs font-medium text-gray-600`} aria-hidden="true">
      <span>{t('task.people.col.name')}</span>
      <span className="hidden md:block">{t('task.people.col.role')}</span>
    </div>
  );
}

export function PersonRow({ item }: RowProps<PersonItem>) {
  const { t } = useI18n();
  return (
    <div className={`${COLUMNS} items-baseline text-sm`}>
      <span className="min-w-0 break-words font-semibold text-gray-900" data-testid="task.people.name">
        {item.name}
      </span>
      <span data-testid="task.people.role">
        {item.person.roles.map((role) => t(`task.people.role.${role}`)).join(', ')}
      </span>
    </div>
  );
}

/** Instead of the rows: the failed first read, the loading, or that nobody takes part. */
export function NoPeople(props: { readonly list: PagedList<TaskPerson>; readonly again: () => void }) {
  const { t } = useI18n();
  const { list, again } = props;
  if (list.rows === null && list.code !== null)
    return <FailedRead textKey="task.people.failed" code={list.code} retry={again} testId="task.people.failed" />;
  return (
    <p className="text-sm text-gray-600" data-testid={list.rows === null ? 'task.people.loading' : 'task.people.empty'}>
      {t(list.rows === null ? 'task.people.loading' : 'task.people.empty')}
    </p>
  );
}

export function PeopleTab({ orgId, taskId }: TaskTabProps) {
  const { t } = useI18n();
  const { list, total, item, again } = useTaskPeople(orgId, taskId, OVERVIEW_LIMIT);
  const rows = list.rows ?? [];
  return (
    <Card title={t('task.tab.people')} titleId={`${orgId}-people`} testId="task.people.card">
      <div className="flex flex-col gap-2 px-4 pb-4">
        {rows.length === 0 ? (
          <NoPeople list={list} again={again} />
        ) : (
          <>
            {list.code !== null && (
              <FailedRead textKey="task.people.failed" code={list.code} retry={again} testId="task.people.failed" />
            )}
            <Overview
              total={total}
              bound={COUNTED_MAX}
              more={list.more}
              limit={OVERVIEW_LIMIT}
              allTo={`/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}/people`}
              testId="task.people"
            >
              <PeopleHead />
              <OverviewList<PersonItem>
                items={rows.map(item)}
                getKey={personItemKey}
                Row={PersonRow}
                rowAttributes={personItemAttributes}
                label={t('task.people.label')}
                framed={false}
                testId="task.people"
              />
            </Overview>
          </>
        )}
      </div>
    </Card>
  );
}
