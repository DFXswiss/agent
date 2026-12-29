// "Who worked on it" (ADR-650, `core/pulls/involvement`): the tasks involved in a pull request, one row each, the ten
// newest with the link to all of them and the hub's number of them (`InvolvedAll.tsx`) – its title (a link to the task;
// the row's own linked task, whose title the row shows already, as "the linked task") and one line with each session
// that took part (and every main session) with its kind, model and roles with their times (a review with the number of
// its reviewing session, a push after a review), then a person's entries and how many further sessions of the task took
// no part. Rows that did not verify are counted, never shown; a task whose entries the hub cut says so; a pull request
// no task of the workgroup touched says that. The part is read only when the person asks for it; a failed read can be
// repeated.
//
// - `Involved`: the part of a pull-request row (`PullRow`), opened with "Who worked on it".
// - `InvolvedLookup`: "Who worked on a pull request?" of the workgroup's view – for any pasted address (`owner/repo#n`
//   or the GitHub address), also for a pull request without a link, the lookup (`core/pulls/responsible.ts`
//   `lookupPull`) answers first who is responsible - the task and the person, over every workgroup the user reads
//   (`Responsible.tsx`, PR-LIST-OPEN) - and then the same part as a row's. "Paste a pull-request address" (`LinkForm`)
//   links one; this only reads.
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { addressWith } from '../../core/calm/query';
import { logTime } from '../../core/calm/time';
import { rowModel } from '../../core/chat/claude';
import { formatNumber, localTimeZone } from '../../core/i18n/format';
import { parsePullAddress, type PullRef } from '../../core/pulls/address';
import { deepLinkPath, EPOCH_KEY, INVOLVED_LIST, LIST_KEY, TAG_KEY } from '../../core/pulls/deeplink';
import { lookupPull, type PullLookup } from '../../core/pulls/responsible';
import type { I18n } from '../../core/i18n';
import {
  type Entry,
  firstInvolved,
  type Involvement,
  type InvolvedTask,
  type LinkPlace,
  type Target,
} from '../../core/pulls/involvement';
import type { PullLink } from '../../core/pulls/state';
import { sendErrorCode } from '../../core/tasks/send';
import { Overview, OverviewList } from '../calm/Overview';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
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
    const model = session.modelId === null ? '' : ` · ${rowModel(session, '')}`;
    const roles = session.roles.map((entry) => entryText(t, time, entry)).join(', ');
    return roles === '' ? `${kind}${model}` : `${kind}${model}: ${roles}`;
  });
  if (task.unplaced.length > 0) {
    parts.push(task.unplaced.map((entry) => entryText(t, time, entry)).join(', '));
  }
  const rest = task.sessions.length - shown.length;
  // with sessions the hub left out nobody here knows how many took no part (`InvolvedNotes` says there are more)
  if (rest > 0 && !task.sessionsCut) parts.push(t('pulls.involved.sessions.more', { count: String(rest) }));
  return parts.join('; ');
}

/** An involved task with what its row needs; `own`: the task the surrounding row names already. */
export interface InvolvedItem {
  readonly org: string;
  readonly task: InvolvedTask;
  readonly own: boolean;
}

export const involvedKey = ({ task }: InvolvedItem): string => task.taskId;
export const involvedAttributes = ({ task }: InvolvedItem) => ({
  'data-testid': 'pulls.involved.task',
  'data-task': task.taskId,
});

/** One task with the line of its sessions. */
export function InvolvedRow({ item }: RowProps<InvolvedItem>) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  // the times of a log, without milliseconds (ADR-796 C7)
  const time = (at: string) => logTime(Date.parse(at), { locale, timeZone: localTimeZone(), now });
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm">
      <TaskTitle org={item.org} task={item.task.taskId} own={item.own} />
      <p className="break-words text-gray-700" data-testid="pulls.involved.line">
        {taskLine(t, time, item.task)}
      </p>
    </div>
  );
}

/** What the answer says of itself: tasks, entries or sessions left out, or rows that could not be verified. */
export function InvolvedNotes({ found }: { readonly found: Pick<Involvement, 'unverified' | 'truncated'> }) {
  const { t, locale } = useI18n();
  const { unverified, truncated } = found;
  return (
    <>
      {truncated && (
        <p className="text-sm text-amber-900" data-testid="pulls.involved.truncated">
          {t('pulls.involved.truncated')}
        </p>
      )}
      {unverified > 0 && (
        <p className="text-sm text-amber-900" data-testid="pulls.involved.unverified">
          {t('pulls.involved.unverified', { count: formatNumber(unverified, locale) })}
        </p>
      )}
    </>
  );
}

/** The page of all tasks of `target`: the pull request's own, or the workgroup's list page with the epoch and the tag of
 *  a link that names no pull request here. */
function allPath(org: string, wg: string, { pull, place }: LinkTarget): string {
  if (pull !== null) return addressWith(`${deepLinkPath(pull)}/all`, { [LIST_KEY]: INVOLVED_LIST, org, wg });
  const page = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}/pulls/all`;
  return addressWith(page, { [LIST_KEY]: INVOLVED_LIST, [EPOCH_KEY]: String(place.epoch), [TAG_KEY]: place.tag });
}

/** The found tasks and sessions (module comment); `own` is the task the surrounding row names already. */
function Found({ org, wg, target, found, own }: Omit<ReadingProps, 'status'> & { readonly found: Involvement }) {
  const { t } = useI18n();
  const { tasks } = found;
  return (
    <section
      className="flex flex-col gap-2 text-sm"
      aria-label={t('pulls.involved.title')}
      data-testid="pulls.involved"
    >
      <h3 className="font-semibold">{t('pulls.involved.title')}</h3>
      {/* where tasks are missing nobody knows that none took part: the note below says so alone */}
      {tasks.length === 0 && !found.more ? (
        !found.truncated && (
          <p className="text-gray-700" data-testid="pulls.involved.none" data-older={found.older ? 'yes' : 'no'}>
            {t(found.older ? 'pulls.involved.older' : 'pulls.involved.none')}
          </p>
        )
      ) : (
        <Overview
          total={found.total}
          more={found.more}
          allTo={allPath(org, wg, target)}
          testId="pulls.involved.overview"
        >
          <OverviewList
            items={tasks.map((task): InvolvedItem => ({ org, task, own: task.taskId === own }))}
            getKey={involvedKey}
            Row={InvolvedRow}
            rowAttributes={involvedAttributes}
            label={t('pulls.involved.title')}
            framed={false}
            testId="pulls.involved.list"
          />
        </Overview>
      )}
      <InvolvedNotes found={found} />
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
      setStatus({ kind: 'ready', found: await firstInvolved(app.tasks, org, wg, target) });
    } catch (failure) {
      setStatus({ kind: 'error', code: sendErrorCode(failure) });
    }
  };
  return { status, read };
}

/** What the page of all tasks is named by: the pull request, or the place of a link that names none here. */
type LinkTarget =
  { readonly pull: PullRef; readonly place?: undefined } | { readonly pull: null; readonly place: LinkPlace };

interface ReadingProps {
  /** The state of a read that was asked for. */
  readonly status: Exclude<Status, { kind: 'closed' }>;
  readonly org: string;
  readonly wg: string;
  readonly target: LinkTarget;
  readonly own: string | null;
}

function Reading({ status, org, wg, target, own }: ReadingProps) {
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
  return <Found org={org} wg={wg} target={target} found={status.found} own={own} />;
}

/** The part of a pull-request row (module comment). */
export function Involved({ org, link }: { readonly org: string; readonly link: PullLink }) {
  const { t } = useI18n();
  const { status, read } = useInvolvement(org, link.wg);
  const { pull, epoch, tag } = link;
  const target: LinkTarget = pull === null ? { pull, place: { epoch, tag } } : { pull };
  const of = { org, wg: link.wg, target, own: link.taskId };
  if (status.kind === 'closed' || status.kind === 'error') {
    return (
      <div className="flex flex-col gap-2">
        {status.kind === 'error' && <Reading status={status} {...of} />}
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
  return <Reading status={status} {...of} />;
}

type Lookup =
  | { kind: 'closed' }
  | { kind: 'loading'; pull: PullRef }
  | { kind: 'ready'; pull: PullRef; found: PullLookup }
  | { kind: 'error'; pull: PullRef; code: string };

/** "Who worked on a pull request?" of the workgroup's view (module comment): who is responsible first
 *  (`ResponsibleAnswer`), then who worked on it in this workgroup. */
export function InvolvedLookup({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [address, setAddress] = useState('');
  const [invalid, setInvalid] = useState(false);
  const [lookup, setLookup] = useState<Lookup>({ kind: 'closed' });
  const read = async (ref: PullRef) => {
    setLookup({ kind: 'loading', pull: ref });
    try {
      setLookup({ kind: 'ready', pull: ref, found: await lookupPull(app.tasks, org, wg, ref) });
    } catch (failure) {
      setLookup({ kind: 'error', pull: ref, code: sendErrorCode(failure) });
    }
  };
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
        disabled={address.trim() === '' || lookup.kind === 'loading'}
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
        <ResponsibleAnswer pull={lookup.pull} org={org} wg={wg} found={lookup.found.responsible} />
      )}
      {!invalid && lookup.kind !== 'closed' && (
        <Reading
          status={lookup.kind === 'ready' ? { kind: 'ready', found: lookup.found.involvement } : lookup}
          org={org}
          wg={wg}
          target={{ pull: lookup.pull }}
          own={null}
        />
      )}
    </form>
  );
}
