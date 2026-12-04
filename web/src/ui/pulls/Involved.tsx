// "Who worked on it" (ADR-650, `core/pulls/involvement`): every task involved in a pull request – its title (a link to
// the task; the row's own linked task, whose title the row shows already, as "the linked task"), its roles and when –
// and under it each session the hub names for the task: the main session and the subagents under them, with their
// model and their own roles (a review with the number of its reviewing session, a push after a review). Rows that did
// not verify are counted, never shown; a list the hub cut says so; a pull request no platform task touched says that,
// with how a person links it. The part is read only when the person asks for it.
//
// - `Involved`: the part of a pull-request row (`PullRow`), opened with "Who worked on it".
// - `InvolvedLookup`: "Who worked on a pull request?" of the workgroup's view – the same part for any pasted address
//   (`owner/repo#n` or the GitHub address), also for a pull request without a link. "Paste a pull-request address"
//   (`LinkForm`) links one; this only reads.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { formatEventTime, localTimeZone } from '../../core/i18n/format';
import { parsePullAddress } from '../../core/pulls/address';
import { type Entry, type Involvement, readInvolvement, type Target } from '../../core/pulls/involvement';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useTaskTitle } from './hooks';

type Status =
  { kind: 'closed' } | { kind: 'loading' } | { kind: 'ready'; found: Involvement } | { kind: 'error'; code: string };

function TaskTitle({ org, task, own }: { readonly org: string; readonly task: string; readonly own: boolean }) {
  const { t } = useI18n();
  const title = useTaskTitle(task);
  if (own) {
    return (
      <span className="font-medium" data-testid="pulls.involved.own">
        {t('pulls.involved.own')}
      </span>
    );
  }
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
        ? t('pulls.involved.role.after-review')
        : t(`pulls.involved.role.${entry.role}`);
  return (
    <li data-testid="pulls.involved.role" data-role={entry.role}>
      {label} · {time}
    </li>
  );
}

/** The found tasks and sessions (module comment); `own` is the task the surrounding row names already. */
function Found({
  org,
  found,
  own,
}: {
  readonly org: string;
  readonly found: Involvement;
  readonly own: string | null;
}) {
  const { t } = useI18n();
  const { tasks, unverified, truncated } = found;
  return (
    <section
      className="flex flex-col gap-2 text-sm"
      aria-label={t('pulls.involved.title')}
      data-testid="pulls.involved"
    >
      <h3 className="font-semibold">{t('pulls.involved.title')}</h3>
      {tasks.length === 0 && (
        <p className="text-gray-700" data-testid="pulls.involved.none" data-older={found.older ? 'yes' : 'no'}>
          {t(found.older ? 'pulls.involved.older' : 'pulls.involved.none')}
        </p>
      )}
      <ul className="flex flex-col gap-3">
        {tasks.map((task) => (
          <li
            key={task.taskId}
            className="flex flex-col gap-1"
            data-testid="pulls.involved.task"
            data-task={task.taskId}
          >
            <TaskTitle org={org} task={task.taskId} own={task.taskId === own} />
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
      {truncated && (
        <p className="text-amber-900" data-testid="pulls.involved.truncated">
          {t('pulls.involved.truncated')}
        </p>
      )}
      {unverified > 0 && (
        <p className="text-amber-900" data-testid="pulls.involved.unverified">
          {t('pulls.involved.unverified', { count: String(unverified) })}
        </p>
      )}
    </section>
  );
}

/** Reads the involvement of `target` and shows the state of the read (module comment). */
function useInvolvement(org: string, wg: string) {
  const { app } = useAppEnv();
  const [status, setStatus] = useState<Status>({ kind: 'closed' });
  const read = async (target: Target) => {
    setStatus({ kind: 'loading' });
    try {
      setStatus({ kind: 'ready', found: await readInvolvement(app.tasks, org, wg, target) });
    } catch (failure) {
      setStatus({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  return { status, read };
}

function Reading({ status, org, own }: { readonly status: Status; readonly org: string; readonly own: string | null }) {
  const { t, error } = useI18n();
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
  return status.kind === 'ready' ? <Found org={org} found={status.found} own={own} /> : null;
}

/** The part of a pull-request row (module comment). */
export function Involved({ org, link }: { readonly org: string; readonly link: PullLink }) {
  const { t } = useI18n();
  const { status, read } = useInvolvement(org, link.wg);
  if (status.kind === 'closed') {
    return (
      <button
        type="button"
        className="min-h-11 self-start rounded border border-gray-300 px-4"
        onClick={() => void read({ link })}
        data-testid="pulls.involved.open"
      >
        {t('pulls.involved.open')}
      </button>
    );
  }
  return <Reading status={status} org={org} own={link.taskId} />;
}

/** "Who worked on a pull request?" of the workgroup's view (module comment). */
export function InvolvedLookup({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { t } = useI18n();
  const [address, setAddress] = useState('');
  const [invalid, setInvalid] = useState(false);
  const { status, read } = useInvolvement(org, wg);
  return (
    <form
      className="flex flex-col gap-2 rounded border border-gray-200 p-3"
      aria-label={t('pulls.involved.lookup')}
      onSubmit={(event) => {
        event.preventDefault();
        const ref = parsePullAddress(address);
        setInvalid(ref === null);
        if (ref !== null) void read({ ref });
      }}
      data-testid="pulls.involved.lookup"
    >
      <h2 className="font-semibold">{t('pulls.involved.lookup')}</h2>
      <input
        className="min-h-11 w-full min-w-0 rounded border border-gray-300 px-2"
        aria-label={t('pulls.link.label')}
        value={address}
        placeholder={t('pulls.link.placeholder')}
        onChange={(event) => setAddress(event.target.value)}
        data-testid="pulls.involved.lookup.input"
      />
      <button
        type="submit"
        className="min-h-11 self-start rounded border border-gray-300 px-4 disabled:opacity-50"
        disabled={address.trim() === '' || status.kind === 'loading'}
        data-testid="pulls.involved.lookup.submit"
      >
        {t('pulls.involved.open')}
      </button>
      {invalid && (
        <p role="alert" className="text-sm text-red-800" data-testid="pulls.involved.lookup.invalid">
          {t('pulls.link.invalid')}
        </p>
      )}
      {!invalid && <Reading status={status} org={org} own={null} />}
    </form>
  );
}
