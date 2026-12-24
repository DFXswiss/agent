// The to-dos of a task on its tab "Details" (docs/platform/pull-request-records.md, "The to-do list of a task"): the
// card "To-dos" with the task's list (`TodoList`), only while the hub has the switch `task_todos` on; off, nothing is
// rendered and nothing is read. A task without a pull request has the same list: the list belongs to the task.
import '../../core/i18n/lazy/records';
import { useId } from 'react';
import { taskTodosOn } from '../../core/work/features';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Info, InfoRow } from '../calm/Info';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { TodoList } from './TodoList';

export function TaskTodos({
  org,
  wg,
  task,
  writer,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly writer: boolean;
}) {
  const { app } = useAppEnv();
  const on = useStore(taskTodosOn, app.store);
  return on ? <Card org={org} wg={wg} task={task} writer={writer} /> : null;
}

function Card({
  org,
  wg,
  task,
  writer,
}: {
  readonly org: string;
  readonly wg: string;
  readonly task: string;
  readonly writer: boolean;
}) {
  const { t } = useI18n();
  const heading = useId();
  return (
    <section className={CARD_SECTION} aria-labelledby={heading} data-testid="task.details.todos">
      <InfoRow
        info={
          <Info topic={t('records.todos.title')} testId="task.details.todos.info">
            {t('records.todos.intro')}
          </Info>
        }
      >
        <h2 id={heading} className={CARD_TITLE}>
          {t('records.todos.title')}
        </h2>
      </InfoRow>
      <TodoList key={task} org={org} wg={wg} task={task} writer={writer} />
    </section>
  );
}
