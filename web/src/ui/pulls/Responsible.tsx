// The first answer of "Who worked on a pull request?" (PR-LIST-OPEN, `core/pulls/responsible.ts`, shown by
// `InvolvedLookup` of `Involved.tsx` from the same one read): the responsible task (number, title, a link to it) and the
// responsible person (the assignee, else who opened the task), then the other tasks that took part. A pull request
// without a linked task says so. A person the directory names no name for is "a member of the organization" with the
// ID behind a copy control (calm pages C9); a person that cannot be resolved is said in words with the request to
// report it, never shown as unknown and never as a code (C8).
import { Link } from 'react-router-dom';
import { formatNumber } from '../../core/i18n';
import type { Responsible, ResponsibleTask } from '../../core/pulls/responsible';
import { CopyButton } from '../calm/CopyButton';
import { useI18n } from '../i18n';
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

function TaskLine({
  org,
  task,
  lead,
}: {
  readonly org: string;
  readonly task: ResponsibleTask;
  readonly lead: boolean;
}) {
  const { t } = useI18n();
  const title = task.title ?? t('pulls.task.untitled');
  // work management on: the task's key before its title where its topic has keys (ADR-906 section 2; WM-06)
  const label = keyedWords(
    useStoredLabel(task.taskId),
    title,
    `${task.number === null ? '' : `#${task.number} `}${title}`,
  );
  const error = task.personError;
  return (
    <li
      className="flex flex-col gap-1"
      data-testid={lead ? 'pulls.responsible.task' : 'pulls.responsible.other'}
      data-task={task.taskId}
    >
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
    </li>
  );
}

/** The most tasks of other workgroups named here: their number is open (each place of a pull request may name up to
 *  100 tasks), so the rest is counted in one line and stays in the views of their own workgroups (ADR-086 section 1). */
const OTHERS_SHOWN = 10;

/** The responsible part of the lookup (module comment); the other tasks of the view's workgroup `wg` stand in the list
 *  of who worked on it below, so only those of other workgroups are named here (every entry once, 06-web.md 12.3b).
 *  Without a view's workgroup (`wg` null: the deep link of a pull request, PR-DEEP-LINK) every other task is named. */
export function ResponsibleAnswer({
  org,
  wg,
  found,
}: {
  readonly org: string;
  readonly wg: string | null;
  readonly found: Responsible;
}) {
  const { t, locale } = useI18n();
  const others = wg === null ? found.others : found.others.filter((task) => task.wgId !== wg);
  const shown = others.slice(0, OTHERS_SHOWN);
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
        <ul className="flex flex-col gap-2">
          <TaskLine org={org} task={found.task} lead />
        </ul>
      )}
      {others.length > 0 && (
        <>
          <h4 className="font-medium">
            {t(wg === null ? 'pulls.responsible.others.all' : 'pulls.responsible.others')}
          </h4>
          <ul className="flex flex-col gap-2">
            {shown.map((task) => (
              <TaskLine key={task.taskId} org={org} task={task} lead={false} />
            ))}
          </ul>
          {others.length > shown.length && (
            <p className="text-gray-800" data-testid="pulls.responsible.others.more">
              {/* without a view's workgroup there is no "other" workgroup: the line names the further tasks alone */}
              {t(wg === null ? 'pulls.responsible.others.all.more' : 'pulls.responsible.others.more', {
                count: formatNumber(others.length - shown.length, locale),
              })}
            </p>
          )}
        </>
      )}
      {found.unverified > 0 && (
        <p className="text-amber-900" data-testid="pulls.responsible.unverified">
          {t('pulls.involved.unverified', { count: formatNumber(found.unverified, locale) })}
        </p>
      )}
    </section>
  );
}
