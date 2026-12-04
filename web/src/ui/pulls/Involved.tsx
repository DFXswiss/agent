// "Who worked on it" of a pull-request row (ADR-650, `core/pulls/involvement`): on request, every task involved in
// the pull request – its title (a link to the task), its roles and when – and under it each session the hub names for
// the task: the main session and the subagents under it, with their model and their own roles (a review with its
// number, a push after a review as a fix of findings). Rows that did not verify are counted, never shown. The part
// is read only when the person opens it.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { formatEventTime, localTimeZone } from '../../core/i18n/format';
import { type Entry, type Involvement, readInvolvement } from '../../core/pulls/involvement';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useTaskTitle } from './hooks';

type Status =
  { kind: 'closed' } | { kind: 'loading' } | { kind: 'ready'; found: Involvement } | { kind: 'error'; code: string };

function TaskTitle({ org, task }: { readonly org: string; readonly task: string }) {
  const { t } = useI18n();
  const title = useTaskTitle(task);
  return (
    <Link
      className="inline-flex min-h-11 items-center break-words text-blue-800 underline"
      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}`}
      data-testid="pulls.involved.task-link"
    >
      {title.status === 'verified' ? title.text : t('pulls.task.untitled')}
    </Link>
  );
}

function RoleText({ entry }: { readonly entry: Entry }) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const time = formatEventTime(Date.parse(entry.at), { locale, timeZone: localTimeZone(), now });
  const label =
    entry.review !== undefined
      ? t('pulls.involved.role.review', { number: String(entry.review) })
      : entry.afterReview === true
        ? t('pulls.involved.role.fix')
        : t(`pulls.involved.role.${entry.role}`);
  return (
    <li data-testid="pulls.involved.role" data-role={entry.role}>
      {label} · {time}
    </li>
  );
}

export function Involved({ org, link }: { readonly org: string; readonly link: PullLink }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [status, setStatus] = useState<Status>({ kind: 'closed' });
  const open = async () => {
    setStatus({ kind: 'loading' });
    try {
      setStatus({ kind: 'ready', found: await readInvolvement(app.tasks, org, link) });
    } catch (failure) {
      setStatus({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  if (status.kind === 'closed') {
    return (
      <button
        type="button"
        className="min-h-11 self-start rounded border border-gray-300 px-4"
        onClick={() => void open()}
        data-testid="pulls.involved.open"
      >
        {t('pulls.involved.open')}
      </button>
    );
  }
  if (status.kind === 'loading') {
    return (
      <p role="status" className="text-sm text-gray-700" data-testid="pulls.involved.loading">
        {t('pulls.involved.loading')}
      </p>
    );
  }
  if (status.kind === 'error') {
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="pulls.involved.error" data-code={status.code}>
        {error(status.code).title}
      </p>
    );
  }
  const { tasks, unverified } = status.found;
  return (
    <section
      className="flex flex-col gap-2 text-sm"
      aria-label={t('pulls.involved.title')}
      data-testid="pulls.involved"
    >
      <h3 className="font-semibold">{t('pulls.involved.title')}</h3>
      <ul className="flex flex-col gap-3">
        {tasks.map((task) => (
          <li
            key={task.taskId}
            className="flex flex-col gap-1"
            data-testid="pulls.involved.task"
            data-task={task.taskId}
          >
            <TaskTitle org={org} task={task.taskId} />
            <span className="text-gray-700" data-testid="pulls.involved.roles">
              {task.roles.map((role) => t(`pulls.involved.role.${role}`)).join(', ')}
            </span>
            {task.unplaced.length > 0 && (
              <ul className="ml-4 list-disc" data-testid="pulls.involved.unplaced">
                {task.unplaced.map((entry, index) => (
                  <RoleText key={`${entry.role}/${entry.at}/${index}`} entry={entry} />
                ))}
              </ul>
            )}
            <ul className="ml-4 flex flex-col gap-1">
              {task.sessions.map((session) => (
                <li
                  key={session.sessionId}
                  className="flex flex-col"
                  data-testid="pulls.involved.session"
                  data-kind={session.kind}
                  data-session={session.sessionId}
                >
                  <span>
                    {t(`pulls.involved.session.${session.kind}`)}
                    {session.modelId !== null && <span className="text-gray-700"> · {session.modelId}</span>}
                  </span>
                  <ul className="ml-4 list-disc">
                    {session.roles.map((entry, index) => (
                      <RoleText key={`${entry.role}/${entry.at}/${index}`} entry={entry} />
                    ))}
                  </ul>
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
      {unverified > 0 && (
        <p className="text-amber-900" data-testid="pulls.involved.unverified">
          {t('pulls.involved.unverified', { count: String(unverified) })}
        </p>
      )}
    </section>
  );
}
