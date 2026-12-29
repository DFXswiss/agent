// The first answer of "Who worked on a pull request?" (PR-LIST-OPEN, `core/pulls/responsible.ts`, shown by
// `InvolvedLookup` of `Involved.tsx` and by the deep link of a pull request): the responsible task (number, title, a link
// to it) and the responsible person (the assignee, else who opened the task), then the first of the other tasks that took
// part, with the hub's total and the link to the list of all of them (`OthersAll.tsx`), which holds the responsible task
// as well. A pull request
// without a linked task says so. A person the directory names no name for is "a member of the organization" with the
// ID behind a copy control (calm pages C9); a person that cannot be resolved is said in words with the request to
// report it, never shown as unknown and never as a code (C8).
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { PullRef } from '../../core/pulls/address';
import { deepLinkPath, LIST_KEY, OTHERS_LIST, WITHOUT_KEY } from '../../core/pulls/deeplink';
import type { Responsible, ResponsibleTask } from '../../core/pulls/responsible';
import { CopyButton } from '../calm/CopyButton';
import { Overview, OverviewList } from '../calm/Overview';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { useDirectory } from '../screens/tasks/hooks';
import { keyedWords, useStoredLabel } from '../work/TaskName';

/** The person of a task: the directory's name, else the catalog word with the ID behind a copy control. */
function Person({ org, task }: { readonly org: string; readonly task: ResponsibleTask }) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const person = task.person!;
  const name = directory.members.get(person.userId);
  return (
    <p
      className="flex items-center gap-1 text-gray-800"
      data-testid="pulls.responsible.person"
      data-user={person.userId}
      data-rule={person.rule}
    >
      <span>{t(`pulls.responsible.person.${person.rule}`, { name: name ?? t('pulls.responsible.member') })}</span>
      {name === undefined && (
        <CopyButton
          icon
          text={person.userId}
          label={t('pulls.responsible.copy-id')}
          title={t('pulls.responsible.copy-id')}
          testId="pulls.responsible.copy-id"
        />
      )}
    </p>
  );
}

export const taskKey = (task: ResponsibleTask): string => task.taskId;
export const taskAttributes = (task: ResponsibleTask) => ({
  'data-testid': 'pulls.responsible.other',
  'data-task': task.taskId,
});

/** One task with its person: the responsible one, and a row of the others here and on their list page. */
export function TaskRow({ item: task }: RowProps<ResponsibleTask>) {
  const { t } = useI18n();
  const org = task.orgId;
  const title = task.title ?? t('pulls.task.untitled');
  // work management on: the task's key before its title where its topic has keys (ADR-906 section 2; WM-06)
  const label = keyedWords(
    useStoredLabel(task.taskId),
    title,
    `${task.number === null ? '' : `#${task.number} `}${title}`,
  );
  const error = task.personError;
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm">
      <Link
        className="inline-flex min-h-11 items-center break-words text-blue-800 underline"
        to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task.taskId)}`}
        data-testid="pulls.responsible.link"
      >
        {label}
      </Link>
      {task.person !== null ? (
        <Person org={org} task={task} />
      ) : (
        <p role="alert" className="text-red-800" data-testid="pulls.responsible.unresolved" data-code={error!}>
          {t(`pulls.responsible.unresolved.${error!}`)}
        </p>
      )}
    </div>
  );
}

/** The responsible part of the lookup (module comment); the other tasks of the view's workgroup `wg` stand in the list
 *  of who worked on it below, so only those of other workgroups are named here (every entry once, 06-web.md 12.3b).
 *  Without a view's workgroup (`wg` null: the deep link of a pull request, PR-DEEP-LINK) every other task is named. */
export function ResponsibleAnswer({
  pull,
  org,
  wg,
  found,
}: {
  readonly pull: PullRef;
  readonly org: string;
  readonly wg: string | null;
  readonly found: Responsible;
}) {
  const { t, locale } = useI18n();
  const { others } = found;
  // where tasks are missing the link leads on as well, without a number
  const more = others.next !== null || others.truncated;
  const heading = t(wg === null ? 'pulls.responsible.others.all' : 'pulls.responsible.others');
  return (
    <section
      className="flex flex-col gap-2 text-sm"
      aria-label={t('pulls.responsible.title')}
      data-testid="pulls.responsible"
      data-linked={String(found.linked)}
    >
      <h3 className="font-semibold">{t('pulls.responsible.title')}</h3>
      {found.task === null ? (
        <p className="text-gray-800" data-testid="pulls.responsible.none">
          {t('pulls.responsible.none')}
        </p>
      ) : (
        <div data-testid="pulls.responsible.task" data-task={found.task.taskId}>
          <TaskRow item={found.task} />
        </div>
      )}
      {(others.tasks.length > 0 || more) && (
        <>
          <h4 className="font-medium">{heading}</h4>
          <Overview
            total={others.total}
            more={more}
            allTo={`${deepLinkPath(pull)}/all`}
            filters={{ [LIST_KEY]: OTHERS_LIST, org, [WITHOUT_KEY]: wg }}
            testId="pulls.responsible.others.overview"
          >
            <OverviewList
              items={others.tasks}
              getKey={taskKey}
              Row={TaskRow}
              rowAttributes={taskAttributes}
              label={heading}
              framed={false}
              testId="pulls.responsible.others"
            />
          </Overview>
        </>
      )}
      {others.truncated && (
        <p className="text-amber-900" data-testid="pulls.responsible.truncated">
          {t('pulls.involved.truncated')}
        </p>
      )}
      {found.unverified > 0 && (
        <p className="text-amber-900" data-testid="pulls.responsible.unverified">
          {t('pulls.involved.unverified', { count: formatNumber(found.unverified, locale) })}
        </p>
      )}
    </section>
  );
}
