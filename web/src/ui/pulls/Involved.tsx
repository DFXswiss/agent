// "Who worked on it" (ADR-650, `core/pulls/involvement`): every task involved in a pull request, one row each (at
// most the hub's 100) – its title (a link to the task; the row's own linked task, whose title the row shows already,
// as "the linked task") and one line with each session that took part (and every main session) with its kind, model
// and roles with their times (a review with the number of its reviewing session, a push after a review), then a
// person's entries and how many further sessions of the task took no part. Rows that did not verify are counted,
// never shown; a list the hub cut says so; a pull request no task of the workgroup touched says that, with how a
// person links it. The part is read only when the person asks for it; a failed read can be repeated.
//
// - `Involved`: the part of a pull-request row (`PullRow`), opened with "Who worked on it".
// - `InvolvedLookup`: "Who worked on a pull request?" of the workgroup's view – for any pasted address (`owner/repo#n`
//   or the GitHub address), also for a pull request without a link, one read (`core/pulls/responsible.ts`
//   `lookupPull`) answers first who is responsible - the task and the person, over every workgroup the user reads
//   (`Responsible.tsx`, PR-LIST-OPEN) - and then the same part as a row's. "Paste a pull-request address" (`LinkForm`)
//   links one; this only reads.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { logTime } from '../../core/calm/time';
import { localTimeZone } from '../../core/i18n/format';
import { parsePullAddress, type PullRef } from '../../core/pulls/address';
import { lookupPull, type PullLookup } from '../../core/pulls/responsible';
import type { I18n } from '../../core/i18n';
import {
  type Entry,
  type Involvement,
  type InvolvedTask,
  readInvolvement,
  type Target,
} from '../../core/pulls/involvement';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useTaskTitle } from './hooks';
import { useKeyedText } from '../work/TaskName';
import { ResponsibleAnswer } from './Responsible';
import { FORM_FIELD, FORM_LABEL } from '../calm/Card';
import { PRIMARY } from '../screens/members/ActionDialog';

type Status =
  { kind: 'closed' } | { kind: 'loading' } | { kind: 'ready'; found: Involvement } | { kind: 'error'; code: string };

function TaskTitle({ org, task, own }: { readonly org: string; readonly task: string; readonly own: boolean }) {
  const { t } = useI18n();
  const title = useTaskTitle(task);
  // work management on: the task's key before its title (ADR-906 section 2; WM-06)
  const named = useKeyedText(task, title.status === 'verified' ? title.text : t('pulls.task.untitled'));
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
      {named}
    </Link>
  );
}

/** The text of one entry: its role (a review with its number, a push after a review) and its time. */
function entryText(t: I18n['t'], time: (at: string) => string, entry: Entry): string {
  const label =
    entry.review !== undefined
      ? t('pulls.involved.role.review', { number: String(entry.review) })
      : entry.afterReview === true
        ? t('pulls.involved.role.after-review')
        : t(`pulls.involved.role.${entry.role}`);
  return `${label} (${time(entry.at)})`;
}

/**
 * The line of a task: each session with a part in the pull request (and every main session) with its kind, model and
 * entries, then the entries of no listed session, and how many further sessions of the task took no part. One text,
 * so every entry stands once (06-web.md section 12.3b) and the task stays one row of a bounded list.
 */
function taskLine(t: I18n['t'], time: (at: string) => string, task: InvolvedTask): string {
  const shown = task.sessions.filter((session) => session.kind === 'main' || session.roles.length > 0);
  const parts = shown.map((session) => {
    const kind = t(`pulls.involved.session.${session.kind}`);
    const model = session.modelId === null ? '' : ` · ${session.modelId}`;
    const roles = session.roles.map((entry) => entryText(t, time, entry)).join(', ');
    return roles === '' ? `${kind}${model}` : `${kind}${model}: ${roles}`;
  });
  if (task.unplaced.length > 0) {
    parts.push(task.unplaced.map((entry) => entryText(t, time, entry)).join(', '));
  }
  const rest = task.sessions.length - shown.length;
  if (rest > 0) parts.push(t('pulls.involved.sessions.more', { count: String(rest) }));
  return parts.join('; ');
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
  const { t, locale } = useI18n();
  const now = useNow(false);
  // the times of a log, without milliseconds (ADR-796 C7)
  const time = (at: string) => logTime(Date.parse(at), { locale, timeZone: localTimeZone(), now });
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
      <ul className="flex flex-col gap-4">
        {tasks.map((task) => (
          <li
            key={task.taskId}
            className="flex flex-col gap-1"
            data-testid="pulls.involved.task"
            data-task={task.taskId}
          >
            <TaskTitle org={org} task={task.taskId} own={task.taskId === own} />
            <p className="break-words text-gray-700" data-testid="pulls.involved.line">
              {taskLine(t, time, task)}
            </p>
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
  if (status.kind === 'closed' || status.kind === 'error') {
    return (
      <div className="flex flex-col gap-2">
        {status.kind === 'error' && <Reading status={status} org={org} own={link.taskId} />}
        <button
          type="button"
          className="min-h-11 self-start rounded border border-gray-300 px-4"
          onClick={() => void read({ link })}
          data-testid="pulls.involved.open"
        >
          {t('pulls.involved.open')}
        </button>
      </div>
    );
  }
  return <Reading status={status} org={org} own={link.taskId} />;
}

type Lookup =
  { kind: 'closed' } | { kind: 'loading' } | { kind: 'ready'; found: PullLookup } | { kind: 'error'; code: string };

/** "Who worked on a pull request?" of the workgroup's view (module comment): one read answers who is responsible
 *  first (`ResponsibleAnswer`), then who worked on it in this workgroup. */
export function InvolvedLookup({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [address, setAddress] = useState('');
  const [invalid, setInvalid] = useState(false);
  const [lookup, setLookup] = useState<Lookup>({ kind: 'closed' });
  const read = async (ref: PullRef) => {
    setLookup({ kind: 'loading' });
    try {
      setLookup({ kind: 'ready', found: await lookupPull(app.tasks, org, wg, ref) });
    } catch (failure) {
      setLookup({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  const status: Status =
    lookup.kind === 'ready' ? { kind: 'ready', found: lookup.found.involvement } : (lookup as Status);
  return (
    <form
      // the form stands in the disclosure "Who worked on a pull request?" of the landing page, which names it (ADR-796)
      className="flex flex-col gap-2"
      aria-label={t('pulls.involved.lookup')}
      onSubmit={(event) => {
        event.preventDefault();
        const ref = parsePullAddress(address);
        setInvalid(ref === null);
        if (ref !== null) void read(ref);
      }}
      data-testid="pulls.involved.lookup"
    >
      {/* the design's form: the field with its label above, at most 560 px, the primary "Look up" left below it */}
      <label className={`${FORM_LABEL} max-w-[560px]`}>
        {t('pulls.link.label')}
        <input
          className={FORM_FIELD}
          value={address}
          placeholder={t('pulls.link.placeholder')}
          onChange={(event) => setAddress(event.target.value)}
          data-testid="pulls.involved.lookup.input"
        />
      </label>
      <button
        type="submit"
        className={`${PRIMARY} self-start`}
        disabled={address.trim() === '' || status.kind === 'loading'}
        data-testid="pulls.involved.lookup.submit"
      >
        {t('pulls.involved.lookup.submit')}
      </button>
      {invalid && (
        <p role="alert" className="text-sm text-red-800" data-testid="pulls.involved.lookup.invalid">
          {t('pulls.link.invalid')}
        </p>
      )}
      {!invalid && lookup.kind === 'ready' && lookup.found.responsible !== null && (
        <ResponsibleAnswer org={org} wg={wg} found={lookup.found.responsible} />
      )}
      {!invalid && <Reading status={status} org={org} own={null} />}
    </form>
  );
}
