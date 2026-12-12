// "Who is responsible for a pull request?" of the "Pull requests" view (PR-LIST-OPEN, `core/pulls/responsible.ts`):
// the person enters a pull request (`owner/repo#n` or its GitHub address) and gets, as they submit, the responsible
// task (number, title, a link to it) and the responsible person (the assignee, else who opened the task), then every
// other task that took part. A pull request without a linked task says so. A person that cannot be resolved is shown
// as such with its reason and the request to report it – never as an unknown person.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { parsePullAddress } from '../../core/pulls/address';
import { readResponsible, type Responsible, type ResponsibleTask } from '../../core/pulls/responsible';
import { sendErrorCode } from '../../core/tasks/send';
import { useI18n } from '../i18n';
import { useDirectory } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';

type Status =
  { kind: 'idle' } | { kind: 'loading' } | { kind: 'ready'; found: Responsible } | { kind: 'error'; code: string };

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
  const directory = useDirectory(org, true);
  const name = task.person === null ? null : (directory.members.get(task.person.userId) ?? task.person.userId);
  const label = `${task.number === null ? '' : `#${task.number} `}${task.title ?? t('pulls.task.untitled')}`;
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
        <p
          className="text-gray-800"
          data-testid="pulls.responsible.person"
          data-user={task.person.userId}
          data-rule={task.person.rule}
        >
          {t(`pulls.responsible.person.${task.person.rule}`, { name: name! })}
        </p>
      ) : (
        <p
          role="alert"
          className="text-red-800"
          data-testid="pulls.responsible.unresolved"
          data-code={task.personError!}
        >
          {t('pulls.responsible.unresolved', { code: task.personError! })}
        </p>
      )}
    </li>
  );
}

function Found({ org, found }: { readonly org: string; readonly found: Responsible }) {
  const { t } = useI18n();
  return (
    <section className="flex flex-col gap-2 text-sm" data-testid="pulls.responsible" data-linked={String(found.linked)}>
      {found.task === null ? (
        <p className="text-gray-800" data-testid="pulls.responsible.none">
          {t('pulls.responsible.none')}
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          <TaskLine org={org} task={found.task} lead />
        </ul>
      )}
      {found.others.length > 0 && (
        <>
          <h3 className="font-semibold">{t('pulls.responsible.others')}</h3>
          <ul className="flex flex-col gap-2">
            {found.others.map((task) => (
              <TaskLine key={task.taskId} org={org} task={task} lead={false} />
            ))}
          </ul>
        </>
      )}
      {found.unverified > 0 && (
        <p className="text-amber-900" data-testid="pulls.responsible.unverified">
          {t('pulls.involved.unverified', { count: String(found.unverified) })}
        </p>
      )}
    </section>
  );
}

/** The lookup of the "Pull requests" view (module comment). */
export function ResponsibleLookup({ org }: { readonly org: string }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [address, setAddress] = useState('');
  const [invalid, setInvalid] = useState(false);
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const submit = async () => {
    const ref = parsePullAddress(address);
    setInvalid(ref === null);
    if (ref === null) return;
    setStatus({ kind: 'loading' });
    try {
      setStatus({ kind: 'ready', found: await readResponsible(app.tasks, org, ref) });
    } catch (failure) {
      setStatus({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  return (
    <form
      className="flex flex-col gap-2 rounded border border-gray-200 p-3"
      aria-label={t('pulls.responsible.lookup')}
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      data-testid="pulls.responsible.lookup"
    >
      <h2 className="font-semibold">{t('pulls.responsible.lookup')}</h2>
      <input
        className="min-h-11 w-full min-w-0 rounded border border-gray-300 px-2"
        aria-label={t('pulls.link.label')}
        value={address}
        placeholder={t('pulls.link.placeholder')}
        onChange={(event) => setAddress(event.target.value)}
        data-testid="pulls.responsible.input"
      />
      <button
        type="submit"
        className="min-h-11 self-start rounded border border-gray-300 px-4 disabled:opacity-50"
        disabled={address.trim() === '' || status.kind === 'loading'}
        data-testid="pulls.responsible.submit"
      >
        {t('pulls.responsible.submit')}
      </button>
      {invalid && (
        <p role="alert" className="text-sm text-red-800" data-testid="pulls.responsible.invalid">
          {t('pulls.link.invalid')}
        </p>
      )}
      {!invalid && status.kind === 'loading' && (
        <p role="status" className="text-sm text-gray-700" data-testid="pulls.responsible.loading">
          {t('pulls.responsible.loading')}
        </p>
      )}
      {!invalid && status.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="pulls.responsible.error" data-code={status.code}>
          {error(status.code).title}
        </p>
      )}
      {!invalid && status.kind === 'ready' && <Found org={org} found={status.found} />}
    </form>
  );
}
