// Time tracking and estimates in the detail column (ADR-906 sections 9 and 10; work package WM-17).
//
// - **The figures** are the hub's (invariant 7): the original and the remaining estimate and the time spent of the task's
//   row (`task_row.time`), and with children the sums of the per-reader object (`time_total`). Units are presentation:
//   `2w 3d 4h 30m`, a day of 8 hours and a week of 5 days, as the agent tool writes them.
// - **The estimates** change through `PUT /v1/tasks/{task}/fields` (a writer): pending until the hub answers, the
//   refusal in words, the button the form came from keeps the focus.
// - **Log time** opens a form in place (a writer): how long, when, the sealed note, and what happens to the remaining
//   estimate (`auto` lowers it, `set`, `leave`). The log is sent with an ID chosen once per start, length and replaced
//   log - what the hub compares to know a repetition -, so a send after a lost answer is the same log, also with another
//   note; the note is sealed after the hub accepted the log (ADR-046). A note that could not be stored stays in the
//   form, to be saved again or left. A correction starts from the log and its note. Escape and "Cancel" close the
//   form and give the focus back to its opener.
// - **The logs**: the newest `WORKLOGS_SHOWN` of the hub's list, live, voided and replaced alike, each as the hub holds
//   it - a voided log is struck through and named so, a replaced one names its correction; nothing is ever removed.
//   The start is the calm time label (relative, the exact time on demand), a state the calm state label. The row's menu (`RowMenu`) holds "Correct", which
//   opens the form for a new log that replaces it, and - last, below a line, in red - "Void", which cannot be undone and
//   is asked in the shared confirmation dialog first (calm pages C13; own logs, another person's for an admin).
//   The hub's answer to a log, a correction or a void is applied to the list in place (`useLogPages`): no list is read
//   again, and a changed row keeps the focus. "Show all work logs" leads to the full list (`WorkLogsScreen.tsx`).
import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { exactTime } from '../../../../core/calm/time';
import { localTimeZone } from '../../../../core/i18n';
import { putFields } from '../../../../core/tasks/tickets';
import { sendErrorCode } from '../../../../core/tasks/send';
import { pageRefusal } from '../../../../core/work/transitions';
import {
  type Adjust,
  applyLogChange,
  ESTIMATE_MAX,
  formatDuration,
  type LogInput,
  logProblem,
  logState,
  loadNotes,
  loadWorkLogs,
  logWork,
  mayCorrect,
  newLogId,
  NOTE_MAX,
  notesOf,
  type NotesKnown,
  parseDuration,
  rowTime,
  startedAt,
  type TaskTime,
  voidWorkLog,
  type WorkLog,
  WORKLOGS_SHOWN,
  writeNote,
} from '../../../../core/work/worklogs';
import { useFocusAfter } from '../../../a11y/focusAfter';
import { LiveRegion } from '../../../a11y/LiveRegion';
import { Info, InfoField } from '../../../calm/Info';
import { RowMenu } from '../../../calm/RowMenu';
import { StateLabel } from '../../../calm/StateLabel';
import { TimeLabel } from '../../../calm/TimeLabel';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { personName } from '../../../names/names';
import { useAppEnv } from '../../../shell/context';
import { PendingMark, RefusalBox } from '../../../work/DragDrop';
import { useReader } from '../../../work/hooks';
import { ActionDialog } from '../../members/ActionDialog';
import { useOrgView } from '../../tasks/hooks';
import type { DetailSectionProps } from './DetailColumn';
import { DetailItem, focusBack, refusedText, useSaid, useTaskWords } from './parts';
import '../../../../core/i18n/lazy/watching';

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** The look of a button and of a field of the sections of the detail column that edit in place (also the dates, WM-22). */
export const BUTTON =
  'inline-flex min-h-11 items-center rounded-lg border border-theme-border px-4 text-sm font-medium text-theme-text hover:bg-theme-surface-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus disabled:opacity-50 md:min-h-8';
export const FIELD =
  'min-h-11 w-full min-w-0 rounded border border-theme-border bg-theme-surface px-2 text-sm text-theme-text md:min-h-8';

/** An estimate in words: its duration, or "none". */
const estimateText = (t: Translate, seconds: number | null): string =>
  seconds === null ? t('watching.time.none') : formatDuration(seconds);

/** The pages of the logs read so far (newest first), the cursor of the next page - after a failed read the cursor it
 *  failed with -, and the state of the newest read. */
export interface LogPages {
  readonly status: 'loading' | 'ready' | 'error';
  readonly code: string | null;
  readonly logs: readonly WorkLog[];
  readonly next: string | null;
}

/**
 * The logs of `task` in pages of `limit`: the first page at once, a further page (or the page whose read failed) on
 * `readOn`. A change the hub answered (`logWork`, `voidWorkLog`) is applied in place (`applyLogChange`): the pages read
 * stay, so a log of a later page and its focus stay where they are, and a failed read keeps what was read before.
 */
export function useLogPages(task: string, limit: number, enabled = true) {
  const { app } = useAppEnv();
  const [pages, setPages] = useState<LogPages>({ status: 'loading', code: null, logs: [], next: null });
  const [asked, setAsked] = useState<{ readonly cursor: string | null; readonly attempt: number }>({
    cursor: null,
    attempt: 0,
  });
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    loadWorkLogs(app.tasks, task, asked.cursor, limit).then(
      // a log applied here while the page was read (`apply`) may be on the page too: it stands once, as applied
      (page) =>
        live &&
        setPages((was) => {
          const known = new Set(was.logs.map((log) => log.worklog_id));
          const fresh = page.logs.filter((log) => !known.has(log.worklog_id));
          return { status: 'ready', code: null, logs: [...was.logs, ...fresh], next: page.next };
        }),
      // the cursor stays the one that failed: "Read again" reads that page again
      (failure: unknown) =>
        live && setPages((was) => ({ ...was, status: 'error', code: sendErrorCode(failure), next: asked.cursor })),
    );
    return () => {
      live = false;
    };
  }, [app, task, asked, limit, enabled]);
  /** Reads the next page, or the page whose read failed, again. */
  const next = pages.next;
  const readOn = useCallback(() => {
    setPages((was) => ({ ...was, status: 'loading', code: null }));
    setAsked((before) => ({ cursor: next, attempt: before.attempt + 1 }));
  }, [next]);
  /** Applies a change the hub answered in place (module comment). */
  const apply = useCallback((log: WorkLog) => {
    setPages((was) => ({ ...was, logs: applyLogChange(was.logs, log) }));
  }, []);
  return { pages, readOn, apply };
}

/** Whether the note of a log was read: `loading` until it was, `error` when its read failed. */
export type NoteStatus = 'loading' | 'ready' | 'error';

/**
 * The notes of the logs `ids` a list shows, from the store, and per log whether its note was read (`loadNotes`). Only
 * what is new is read: the newest page of notes once, then the notes of logs not asked for before - a log logged,
 * corrected or voided here, a row that came into view -, never the newest page again and never a note twice. The reads
 * go one after the other, so a list that changes while one runs never starts it again. A log whose read failed is said
 * as a failure with "Read again" (`retry`); it is also asked for again when the list changes. A note the store holds
 * counts as read, whatever a read answered. `cover` (default `ids`) names the logs whose notes the map
 * holds as the store has them - every loaded log of the full list, so its search finds a stored note also of a row not
 * rendered, without a request. The hook belongs to one task: its page is rendered anew for another task (`TaskScreen`,
 * `WorkLogsScreen`).
 */
export function useNotes(row: DetailSectionProps['row'], ids: readonly string[], cover: readonly string[] = ids) {
  const { app } = useAppEnv();
  const key = ids.join(',');
  const [known, setKnown] = useState<NotesKnown | null>(null);
  const [failed, setFailed] = useState<ReadonlySet<string>>(new Set());
  // "Read again": a new round asks for the logs whose read failed (they left `asked` when it failed)
  const [round, setRound] = useState(0);
  // what was asked for (read or on its way), the last answer, and the reads one after the other
  // (an answer after the list is gone sets the state of nothing: React drops it)
  const reads = useRef<{ asked: Set<string>; known: NotesKnown | null; queue: Promise<void> }>({
    asked: new Set(),
    known: null,
    queue: Promise.resolve(),
  });
  useEffect(() => {
    const own = reads.current;
    const todo = (key === '' ? [] : key.split(',')).filter((id) => !own.asked.has(id));
    if (todo.length === 0) return;
    for (const id of todo) own.asked.add(id);
    own.queue = own.queue.then(async () => {
      try {
        own.known = await loadNotes(app.tasks, row.org_id, row.wg_id, row.task_id, todo, own.known);
        setKnown(own.known);
      } catch {
        // said as a failure, and asked for again with the next change of the list
        for (const id of todo) own.asked.delete(id);
        setFailed((was) => new Set([...was, ...todo]));
      }
    });
  }, [app, row.org_id, row.wg_id, row.task_id, key, round]);
  const covered = cover.join(',');
  const select = useMemo(() => notesOf(row.wg_id, covered === '' ? [] : covered.split(',')), [row.wg_id, covered]);
  const notes = useStore(select, app.store);
  // a note the store holds has arrived, whatever a read of it answered: never "being read" or "could not be read"
  const statusOf = (id: string): NoteStatus =>
    typeof notes.get(id) === 'string' || (known !== null && known.ids.has(id))
      ? 'ready'
      : failed.has(id)
        ? 'error'
        : 'loading';
  /** "Read again" of a failed note: the logs whose read failed are asked for again. */
  const retry = useCallback(() => {
    setFailed(new Set());
    setRound((was) => was + 1);
  }, []);
  return { notes, statusOf, retry };
}

export function TimeSection({ row, writer, directory }: DetailSectionProps) {
  const { t } = useI18n();
  const time = rowTime(row);
  const reader = useReader(row.task_id);
  const { state, userId } = useOrgView(row.org_id);
  // the newest logs; read only while the hub sends the time (the switch on): every change applies in place
  const logs = useLogPages(row.task_id, WORKLOGS_SHOWN, time !== null);
  const section = useRef<HTMLDivElement>(null);
  // the hub sends no time while work management is off, and an older hub none at all: the section is not shown
  if (time === null) return null;
  const total = reader.status === 'ready' ? reader.reader.time_total : undefined;
  const children = reader.status === 'ready' ? (reader.reader.children?.total ?? 0) : 0;
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  return (
    <DetailItem label={t('watching.time.label')} testId="task.time" wide focusRef={section}>
      <div className="flex min-w-0 flex-col gap-2">
        <Figures time={time} />
        {total !== undefined && children > 0 && (
          <p className="text-xs text-theme-text-muted" data-testid="task.time.total">
            {t('watching.time.total', {
              spent: formatDuration(total.spent),
              remaining: estimateText(t, total.remaining),
              original: estimateText(t, total.original),
            })}
          </p>
        )}
        {writer && <EstimateEditor row={row} time={time} />}
        {writer && <LogTime row={row} onLogged={logs.apply} />}
        <RecentLogs
          row={row}
          pages={logs.pages}
          readOn={() => {
            // "Read again" goes while the logs are read again, and may be the section's only control (a reader who
            // writes nothing): the section itself keeps the focus, never the body
            section.current!.focus();
            logs.readOn();
          }}
          directory={directory}
          me={userId}
          writer={writer}
          admin={admin}
          onChanged={logs.apply}
        />
      </div>
    </DetailItem>
  );
}

/** The three figures of the hub (module comment). */
function Figures({ time }: { readonly time: TaskTime }) {
  const { t } = useI18n();
  const items: readonly [string, string][] = [
    ['original', estimateText(t, time.original)],
    ['remaining', estimateText(t, time.remaining)],
    ['spent', formatDuration(time.spent)],
  ];
  return (
    <dl className="grid grid-cols-3 gap-2" data-testid="task.time.figures">
      {items.map(([name, value]) => (
        <div key={name} className="flex min-w-0 flex-col" data-testid={`task.time.${name}`}>
          <dt className="text-xs text-theme-text-subtle">{t(`watching.time.${name}`)}</dt>
          <dd className="text-sm font-semibold tabular-nums text-theme-text">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A duration field's text for `seconds` (empty for none). */
const durationText = (seconds: number | null): string => (seconds === null ? '' : formatDuration(seconds));

/** The estimates in a small form (a writer). */
function EstimateEditor({ row, time }: { readonly row: DetailSectionProps['row']; readonly time: TaskTime }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const opener = useRef<HTMLButtonElement>(null);
  const first = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [original, setOriginal] = useState('');
  const [remaining, setRemaining] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState<{ readonly reason: string; readonly text: string } | null>(null);
  const [said, say] = useSaid();
  const ids = { original: useId(), remaining: useId() };
  useEffect(() => {
    if (open) first.current?.focus();
  }, [open]);
  const focusAfter = useFocusAfter();
  const close = () => {
    setOpen(false);
    setProblem(null);
    // a refusal belongs to the form: it goes with it, so its "Dismiss" never aims at the form's gone field
    setRefused(null);
    // after the form is gone its opener takes the focus, never the body
    focusAfter(() => opener.current);
  };
  const parse = (text: string): number | null | 'bad' => {
    if (text.trim() === '') return null;
    const seconds = parseDuration(text);
    return seconds === null || seconds > ESTIMATE_MAX ? 'bad' : seconds;
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const o = parse(original);
    const r = parse(remaining);
    if (o === 'bad' || r === 'bad') {
      setProblem(t('watching.estimate.problem'));
      return;
    }
    const fields = {
      ...(o !== time.original && { estimate_seconds: o }),
      ...(r !== time.remaining && { remaining_seconds: r }),
    };
    if (Object.keys(fields).length === 0) {
      close();
      return;
    }
    setProblem(null);
    setRefused(null);
    setPending(true);
    say(t('watching.estimate.pending', { task }));
    try {
      await putFields(app.tasks, row, fields);
      say(t('watching.estimate.accepted', { task }));
      close();
    } catch (failure) {
      const found = pageRefusal(failure);
      const text = refusedText(t, found, task, '', 'field');
      setRefused({ reason: found.reason, text });
      say(text);
      focusBack(first.current);
    } finally {
      setPending(false);
    }
  };
  return (
    <div className="flex flex-col gap-2" data-testid="task.time.estimate">
      {!open ? (
        <span>
          <button
            ref={opener}
            type="button"
            className={BUTTON}
            aria-expanded={false}
            onClick={() => {
              setOriginal(durationText(time.original));
              setRemaining(durationText(time.remaining));
              setRefused(null);
              setOpen(true);
            }}
            data-testid="task.time.estimate.open"
          >
            {t('watching.estimate.open')}
          </button>
        </span>
      ) : (
        <form
          className="flex flex-col gap-2 rounded border border-theme-border p-2"
          onSubmit={(event) => void submit(event)}
          onKeyDown={(event: KeyboardEvent) => {
            if (event.key === 'Escape' && !pending) {
              event.stopPropagation();
              close();
            }
          }}
          aria-label={t('watching.estimate.open')}
          data-testid="task.time.estimate.form"
        >
          <InfoField
            info={
              <Info topic={t('watching.time.original')} testId="task.time.estimate.info">
                {t('watching.duration.hint')}
              </Info>
            }
          >
            <div className="flex flex-col gap-2">
              <label htmlFor={ids.original} className="text-xs text-theme-text-subtle">
                {t('watching.time.original')}
              </label>
              <input
                id={ids.original}
                ref={first}
                className={FIELD}
                value={original}
                onChange={(event) => setOriginal(event.target.value)}
                placeholder={t('watching.duration.placeholder')}
                data-testid="task.time.estimate.original"
              />
            </div>
          </InfoField>
          <label htmlFor={ids.remaining} className="text-xs text-theme-text-subtle">
            {t('watching.time.remaining')}
          </label>
          <input
            id={ids.remaining}
            className={FIELD}
            value={remaining}
            onChange={(event) => setRemaining(event.target.value)}
            placeholder={t('watching.duration.placeholder')}
            data-testid="task.time.estimate.remaining"
          />
          {problem !== null && (
            <p className="text-sm text-theme-danger-text" data-testid="task.time.estimate.problem">
              {problem}
            </p>
          )}
          <span className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              className={BUTTON}
              aria-disabled={pending || undefined}
              data-testid="task.time.estimate.save"
            >
              {t('watching.estimate.save')}
            </button>
            <button
              type="button"
              className={BUTTON}
              onClick={close}
              disabled={pending}
              data-testid="task.time.estimate.cancel"
            >
              {t('watching.cancel')}
            </button>
            {pending && <PendingMark testId="task.time.estimate.pending" />}
          </span>
        </form>
      )}
      {refused !== null && (
        <RefusalBox
          text={refused.text}
          reason={refused.reason}
          onDismiss={() => {
            setRefused(null);
            // the form stays open with a refusal: its first field takes the focus
            first.current?.focus();
          }}
          testId="task.time.estimate.refused"
        />
      )}
      <LiveRegion text={said.text} round={said.round} testId="task.time.estimate.live" />
    </div>
  );
}

/** `datetime-local` text of `ms` in the reader's zone. */
function localInput(ms: number): string {
  const date = new Date(ms);
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** The form of a log: a new one, or the correction of `replaces` (prefilled with it and its note). */
export function LogForm({
  row,
  replaces,
  replacedNote = '',
  onDone,
  onCancel,
  testId,
}: {
  readonly row: DetailSectionProps['row'];
  readonly replaces: WorkLog | null;
  /** The opened note of `replaces`, which a correction starts from. */
  readonly replacedNote?: string;
  /** The hub accepted the log (and its note, or the person closed without it): what the form says, and the log as the
   *  hub holds it. */
  readonly onDone: (text: string, log: WorkLog) => void;
  readonly onCancel: () => void;
  readonly testId: string;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const first = useRef<HTMLInputElement>(null);
  const noteField = useRef<HTMLTextAreaElement>(null);
  const focusAfter = useFocusAfter();
  const [duration, setDuration] = useState(replaces === null ? '' : formatDuration(replaces.seconds));
  const [started, setStarted] = useState(localInput(replaces === null ? app.tasks.now() : startedAt(replaces)));
  const [note, setNote] = useState(replacedNote);
  // the note of the corrected log may arrive after the form opened: it fills the field until the person typed there
  const [typed, setTyped] = useState(false);
  const [given, setGiven] = useState(replacedNote);
  if (replacedNote !== given) {
    setGiven(replacedNote);
    if (!typed) setNote(replacedNote);
  }
  const [adjust, setAdjust] = useState<Adjust>('auto');
  const [remaining, setRemaining] = useState('');
  const [problem, setProblem] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState<{ readonly reason: string; readonly text: string } | null>(null);
  // the log the hub stored while its note could not be: the typed note stays to be saved again
  const [stored, setStored] = useState<WorkLog | null>(null);
  const [said, say] = useSaid();
  // the log's ID is chosen once per log as the hub tells a repetition apart - its start, its length and the log it
  // replaces (the task and the person are the form's): a send after a lost answer with the same of them is the same log,
  // which the hub takes once and answers again, also with another note or another change of the remaining estimate;
  // another start or length is another log with an ID of its own. Every log the form sent keeps its ID for the form's
  // lifetime (A, then B, then A again sends A's first ID: the hub books A once), with whether it went out before (a send
  // after a failed one, which may or may not have reached the hub)
  const sentLogs = useRef(new Map<string, { readonly id: string; sent: boolean }>());
  const ids = { duration: useId(), started: useId(), note: useId(), remaining: useId(), adjust: useId() };
  useEffect(() => first.current?.focus(), []);
  // What the form says after a resend. The hub answers a repetition with the stored log and the task's time, with no
  // mark of its own (`_repeated` of `worklogs/store.py`), and the log's `created_at` is on the hub's clock, so only a
  // "set" the hub did not take shows it for certain - a new log writes "set" in its own transaction: then the form says
  // that an earlier send stored the log. For "auto" and "leave" the answer cannot tell, so the form says what holds -
  // the log is logged, and the remaining estimate is now the hub's - without a word about an earlier send.
  const outcome = useRef<{ readonly before: boolean; readonly remaining: number | null } | null>(null);
  const words = (log: WorkLog) => {
    const duration = formatDuration(log.seconds);
    if (outcome.current?.before === true) {
      return t('watching.log.stored-before', {
        task,
        duration,
        remaining: estimateText(t, outcome.current.remaining),
      });
    }
    const logged = t(replaces === null ? 'watching.log.accepted' : 'watching.log.corrected', { task, duration });
    return outcome.current === null
      ? logged
      : `${logged} ${t('watching.log.remaining-now', { remaining: estimateText(t, outcome.current.remaining) })}`;
  };
  const saveNote = async (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const log = stored!;
    if (note.trim() === '') {
      onDone(words(log), log);
      return;
    }
    setPending(true);
    say(t('watching.log.note-saving'));
    try {
      await writeNote(app.tasks, row, log.worklog_id, note.trim());
      onDone(words(log), log);
    } catch {
      setPending(false);
      say(t('watching.log.note-kept'));
      noteField.current!.focus();
    }
  };
  if (stored !== null) {
    return (
      <form
        className="flex flex-col gap-2 rounded border border-theme-border p-2"
        onSubmit={(event) => void saveNote(event)}
        aria-label={t('watching.log.note')}
        data-testid={`${testId}.note-kept`}
      >
        <p className="text-sm text-theme-danger-text" data-testid={`${testId}.note-kept.text`}>
          {t('watching.log.note-kept')}
        </p>
        <label htmlFor={ids.note} className="text-xs text-theme-text-subtle">
          {t('watching.log.note')}
        </label>
        <textarea
          id={ids.note}
          ref={noteField}
          className={`${FIELD} min-h-16`}
          value={note}
          maxLength={NOTE_MAX}
          onChange={(event) => setNote(event.target.value)}
          data-testid={`${testId}.note-kept.note`}
        />
        <span className="flex flex-wrap items-center gap-2">
          <button
            type="submit"
            className={BUTTON}
            aria-disabled={pending || undefined}
            data-testid={`${testId}.note-kept.retry`}
          >
            {t('watching.log.note-retry')}
          </button>
          <button
            type="button"
            className={BUTTON}
            disabled={pending}
            onClick={() => onDone(`${words(stored)} ${t('watching.log.note-failed')}`, stored)}
            data-testid={`${testId}.note-kept.close`}
          >
            {t('watching.log.note-close')}
          </button>
          {pending && <PendingMark testId={`${testId}.note-kept.pending`} />}
        </span>
        <LiveRegion text={said.text} round={said.round} testId={`${testId}.live`} />
      </form>
    );
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const seconds = parseDuration(duration);
    const input: LogInput = {
      startedAt: new Date(started).getTime(),
      seconds: seconds ?? 0,
      note,
      adjust,
      ...(adjust === 'set' && { remaining: parseDuration(remaining) ?? -1 }),
      ...(replaces !== null && { replaces: replaces.worklog_id }),
    };
    const found = logProblem(input);
    if (found !== null) {
      setProblem(t(`watching.log.problem.${found}`));
      say(t(`watching.log.problem.${found}`));
      return;
    }
    setProblem(null);
    setRefused(null);
    setPending(true);
    say(t('watching.log.pending', { task }));
    const key = JSON.stringify([input.startedAt, input.seconds, input.replaces ?? null]);
    const sent = sentLogs.current.get(key) ?? { id: newLogId(app.tasks), sent: false };
    sentLogs.current.set(key, sent);
    const resend = sent.sent;
    sent.sent = true;
    try {
      const answer = await logWork(app.tasks, row, input, sent.id);
      const log = answer.log!;
      // after a resend: an untaken "set" proves the earlier send stored the log; otherwise the answer cannot tell
      const remaining = answer.time.remaining;
      outcome.current = resend ? { before: input.adjust === 'set' && remaining !== input.remaining, remaining } : null;
      if (answer.noted) {
        onDone(words(log), log);
        return;
      }
      // the log stands, its note not: the form keeps the typed note to be saved again (module comment)
      setPending(false);
      setStored(log);
      say(t('watching.log.note-kept'));
      focusAfter(() => noteField.current);
    } catch (failure) {
      const reason = pageRefusal(failure);
      // a voided log and the hub's bound of live logs of a task in their own words, never in the children's
      const text = refusedText(t, reason, task, '', 'field', {
        conflict: 'watching.log.refused.voided',
        quota: 'watching.log.refused.quota',
      });
      setRefused({ reason: reason.reason, text });
      say(text);
      setPending(false);
      focusBack(first.current);
    }
  };
  return (
    <form
      className="flex flex-col gap-2 rounded border border-theme-border p-2"
      onSubmit={(event) => void submit(event)}
      onKeyDown={(event: KeyboardEvent) => {
        if (event.key === 'Escape' && !pending) {
          event.stopPropagation();
          onCancel();
        }
      }}
      aria-label={t(replaces === null ? 'watching.log.open' : 'watching.log.correct')}
      data-testid={testId}
    >
      <InfoField
        info={
          <Info topic={t('watching.log.duration')} testId={`${testId}.info`}>
            {t('watching.duration.hint')}
          </Info>
        }
      >
        <div className="flex flex-col gap-2">
          <label htmlFor={ids.duration} className="text-xs text-theme-text-subtle">
            {t('watching.log.duration')}
          </label>
          <input
            id={ids.duration}
            ref={first}
            className={FIELD}
            value={duration}
            onChange={(event) => setDuration(event.target.value)}
            placeholder={t('watching.duration.placeholder')}
            data-testid={`${testId}.duration`}
          />
        </div>
      </InfoField>
      <label htmlFor={ids.started} className="text-xs text-theme-text-subtle">
        {t('watching.log.started')}
      </label>
      <input
        id={ids.started}
        type="datetime-local"
        className={FIELD}
        value={started}
        onChange={(event) => setStarted(event.target.value)}
        data-testid={`${testId}.started`}
      />
      <label htmlFor={ids.note} className="text-xs text-theme-text-subtle">
        {t('watching.log.note')}
      </label>
      <textarea
        id={ids.note}
        className={`${FIELD} min-h-16`}
        value={note}
        maxLength={NOTE_MAX}
        onChange={(event) => {
          setTyped(true);
          setNote(event.target.value);
        }}
        aria-describedby={`${ids.note}-hint`}
        data-testid={`${testId}.note`}
      />
      <p id={`${ids.note}-hint`} className="text-xs text-theme-text-muted">
        {t('watching.log.note.hint')}
      </p>
      <fieldset className="flex flex-col gap-1" data-testid={`${testId}.adjust`}>
        <legend className="text-xs text-theme-text-subtle">{t('watching.log.adjust')}</legend>
        {(['auto', 'set', 'leave'] as const).map((value) => (
          <label key={value} className="inline-flex min-h-11 items-center gap-2 text-sm md:min-h-8">
            <input
              type="radio"
              name={ids.adjust}
              value={value}
              checked={adjust === value}
              onChange={() => setAdjust(value)}
              data-testid={`${testId}.adjust.${value}`}
            />
            {t(`watching.log.adjust.${value}`)}
          </label>
        ))}
      </fieldset>
      {adjust === 'set' && (
        <>
          <label htmlFor={ids.remaining} className="text-xs text-theme-text-subtle">
            {t('watching.time.remaining')}
          </label>
          <input
            id={ids.remaining}
            className={FIELD}
            value={remaining}
            onChange={(event) => setRemaining(event.target.value)}
            placeholder={t('watching.duration.placeholder')}
            data-testid={`${testId}.remaining`}
          />
        </>
      )}
      {problem !== null && (
        <p className="text-sm text-theme-danger-text" data-testid={`${testId}.problem`}>
          {problem}
        </p>
      )}
      {refused !== null && (
        <RefusalBox
          text={refused.text}
          reason={refused.reason}
          onDismiss={() => {
            setRefused(null);
            first.current?.focus();
          }}
          testId={`${testId}.refused`}
        />
      )}
      <span className="flex flex-wrap items-center gap-2">
        <button type="submit" className={BUTTON} aria-disabled={pending || undefined} data-testid={`${testId}.save`}>
          {t(replaces === null ? 'watching.log.save' : 'watching.log.save-correction')}
        </button>
        <button type="button" className={BUTTON} onClick={onCancel} disabled={pending} data-testid={`${testId}.cancel`}>
          {t('watching.cancel')}
        </button>
        {pending && <PendingMark testId={`${testId}.pending`} />}
      </span>
      <LiveRegion text={said.text} round={said.round} testId={`${testId}.live`} />
    </form>
  );
}

/** "Log time" and its form (a writer). */
function LogTime({
  row,
  onLogged,
}: {
  readonly row: DetailSectionProps['row'];
  readonly onLogged: (log: WorkLog) => void;
}) {
  const { t } = useI18n();
  const opener = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [said, say] = useSaid();
  const focusAfter = useFocusAfter();
  const close = () => {
    setOpen(false);
    focusAfter(() => opener.current);
  };
  return (
    <div className="flex flex-col gap-2" data-testid="task.time.log">
      {open ? (
        <LogForm
          row={row}
          replaces={null}
          onDone={(text, log) => {
            say(text);
            onLogged(log);
            close();
          }}
          onCancel={close}
          testId="task.time.log.form"
        />
      ) : (
        <span>
          <button
            ref={opener}
            type="button"
            className={BUTTON}
            aria-expanded={false}
            onClick={() => setOpen(true)}
            data-testid="task.time.log.open"
          >
            {t('watching.log.open')}
          </button>
        </span>
      )}
      <LiveRegion text={said.text} round={said.round} testId="task.time.log.live" />
    </div>
  );
}

/** The newest logs of the hub (module comment). */
function RecentLogs({
  row,
  pages,
  readOn,
  directory,
  me,
  writer,
  admin,
  onChanged,
}: {
  readonly row: DetailSectionProps['row'];
  readonly pages: LogPages;
  readonly readOn: () => void;
  readonly directory: DetailSectionProps['directory'];
  readonly me: string | null;
  readonly writer: boolean;
  readonly admin: boolean;
  readonly onChanged: (log: WorkLog) => void;
}) {
  const { t, error } = useI18n();
  // the newest few (calm pages C3): a log the person logged here stands first, the full list is the sub-page
  const shown = useMemo(() => pages.logs.slice(0, WORKLOGS_SHOWN), [pages.logs]);
  const focusAfter = useFocusAfter();
  const row$ = (worklog: string) => document.querySelector<HTMLElement>(`[data-worklog="${worklog}"]`);
  /** A correction pushes the newest few on: where the corrected log is no longer shown (its row, and the focus in it,
   *  went), the row of the correction takes the focus, never the body. */
  const changed = (log: WorkLog) => {
    onChanged(log);
    const replaced = log.replaces_id;
    if (replaced !== null) focusAfter(() => row$(replaced) ?? row$(log.worklog_id));
  };
  const shownIds = useMemo(() => shown.map((log) => log.worklog_id), [shown]);
  const { notes, statusOf, retry } = useNotes(row, shownIds);
  if (pages.logs.length === 0 && pages.status === 'loading') {
    return (
      <p className="min-h-6 text-sm text-theme-text-muted" data-testid="task.time.logs.loading">
        {t('watching.logs.loading')}
      </p>
    );
  }
  // a failed read is said whenever the newest read failed - also above a log stored here since, which is not the
  // hub's list: the other logs are not known, so neither "Read again" nor the way to the full list goes
  const failed =
    pages.status === 'error' ? (
      <p
        className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
        data-testid="task.time.logs.failed"
        data-code={pages.code}
      >
        {t('watching.logs.failed', { reason: error(pages.code!).title })}
        <button type="button" className={BUTTON} onClick={readOn} data-testid="task.time.logs.retry">
          {t('watching.retry')}
        </button>
      </p>
    ) : null;
  if (pages.logs.length === 0 && failed !== null) return failed;
  if (pages.logs.length === 0) {
    return (
      <p className="text-sm text-theme-text-muted" data-testid="task.time.logs.empty">
        {t(writer ? 'watching.logs.empty.writer' : 'watching.logs.empty')}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-1">
      <h3 className="text-xs font-semibold text-theme-text-subtle">{t('watching.logs.title')}</h3>
      {failed}
      <ul className="flex flex-col gap-2" data-testid="task.time.logs" data-shown={shown.length}>
        {shown.map((log) => (
          <LogRow
            key={log.worklog_id}
            row={row}
            log={log}
            logs={pages.logs}
            note={notes.get(log.worklog_id) ?? null}
            notesStatus={statusOf(log.worklog_id)}
            directory={directory}
            correctable={mayCorrect(log, me, writer, admin)}
            onChanged={changed}
            onRetryNote={retry}
          />
        ))}
      </ul>
      {(pages.next !== null || pages.logs.length > WORKLOGS_SHOWN || failed !== null) && (
        <Link
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}/worklogs`}
          className="min-h-11 text-sm text-theme-accent-text underline md:min-h-0"
          data-testid="task.time.logs.all"
        >
          {t('watching.logs.all')}
        </Link>
      )}
    </div>
  );
}

/**
 * The refusal of a void as the shared dialog says it (its alert, said once). The dialog shows it in the same commit that
 * enables its confirm button again, so it gives that button the focus when it is shown - to try once more, never the
 * body - and needs no other state change to do so.
 */
function VoidRefusal({ text }: { readonly text: string }) {
  useEffect(() => {
    document
      .querySelector<HTMLElement>('[data-testid="task.time.void"] [data-testid="task.time.void.confirm"]')!
      .focus();
  }, []);
  return <>{text}</>;
}

/** One log as the hub holds it, with its sealed note, and "Correct" and "Void" where allowed (module comment). */
export function LogRow({
  row,
  log,
  logs,
  note,
  notesStatus,
  directory,
  correctable,
  onChanged,
  onRetryNote,
}: {
  readonly row: DetailSectionProps['row'];
  readonly log: WorkLog;
  readonly logs: readonly WorkLog[];
  readonly note: string | null | 'locked';
  readonly notesStatus: NoteStatus;
  readonly directory: DetailSectionProps['directory'];
  readonly correctable: boolean;
  /** The hub answered a change of this log: the voided log, or the log that corrects it. */
  readonly onChanged: (log: WorkLog) => void;
  /** "Read again" of a note whose read failed (`useNotes`' `retry`). */
  readonly onRetryNote: () => void;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const task = useTaskWords(row);
  const state = logState(log, logs);
  const person = personName(t, directory, log.user_id);
  const at = startedAt(log);
  const when = exactTime(at, { locale, timeZone: localTimeZone() });
  const duration = formatDuration(log.seconds);
  const item = useRef<HTMLLIElement>(null);
  const focusAfter = useFocusAfter();
  const [editing, setEditing] = useState(false);
  const [asking, setAsking] = useState(false);
  const refusal = useRef('');
  const [said, say] = useSaid();
  const replacement = log.replaces_id === null ? null : logs.find((other) => other.worklog_id === log.replaces_id);
  /** The row's menu button: where the focus goes back after a closed correction form. */
  const menuButton = () => item.current!.querySelector<HTMLElement>('[data-testid="task.time.log.menu.more"]');
  // voiding cannot be undone (calm pages C13): asked in the shared confirmation dialog of destructive changes, whose
  // only confirm button acts; a refusal is said there in the page's words
  const voidIt = async () => {
    say(t('watching.void.pending', { duration, task }));
    try {
      const answer = await voidWorkLog(app.tasks, row, log.worklog_id);
      say(t('watching.void.accepted', { duration, task }));
      // the hub's voided log takes the place of the live one: no list is read again, none is dropped
      onChanged(answer.log!);
    } catch (failure) {
      // a log the task no longer holds is said as the log's, never as the task's; the dialog says it (its error is an
      // alert), so the row's live region does not say it a second time (06-web.md section 5.2e: each event once)
      refusal.current = refusedText(t, pageRefusal(failure), task, '', 'field', {
        conflict: 'watching.log.refused.voided',
        not_found: 'watching.log.refused.gone',
      });
      // the dialog's confirm button was disabled while the hub answered: the refusal it shows takes the focus back to
      // it (`VoidRefusal`), to try once more, never the body
      throw failure;
    }
  };
  const noteText =
    note === 'locked'
      ? t('watching.note.locked')
      : note === null
        ? notesStatus === 'loading'
          ? t('watching.note.loading')
          : notesStatus === 'error'
            ? t('watching.note.failed')
            : null
        : note;
  return (
    <li
      ref={item}
      className="flex min-w-0 flex-col gap-1 rounded border border-theme-border px-2 py-1"
      tabIndex={-1}
      data-testid="task.time.log.item"
      data-worklog={log.worklog_id}
      data-state={state}
    >
      <span
        className={`flex flex-wrap items-baseline gap-x-2 text-sm ${state === 'live' ? 'text-theme-text' : 'text-theme-text-muted line-through'}`}
      >
        <span className="font-semibold tabular-nums" data-testid="task.time.log.duration">
          {duration}
        </span>
        <span data-testid="task.time.log.person">{person}</span>
        <TimeLabel at={at} now={app.tasks.now()} testId="task.time.log.when" />
      </span>
      {state !== 'live' && (
        <StateLabel
          label={t(`watching.log.state.${state}`)}
          tone="neutral"
          code={state}
          wrap
          testId="task.time.log.state"
        />
      )}
      {replacement !== undefined && replacement !== null && (
        <span className="text-xs text-theme-text-muted" data-testid="task.time.log.replaces">
          {t('watching.log.replaces', { duration: formatDuration(replacement.seconds) })}
        </span>
      )}
      {noteText !== null && (
        <span
          className="whitespace-pre-wrap text-sm text-theme-text [overflow-wrap:anywhere]"
          data-testid="task.time.log.note"
        >
          {noteText}
        </span>
      )}
      {note === null && notesStatus === 'error' && (
        // a note whose read failed is read again on request; the button goes while it is read, so the row itself takes
        // the focus first (as after "Void" and "Correct"), never the body
        <span>
          <button
            type="button"
            className={BUTTON}
            onClick={() => {
              item.current!.focus();
              onRetryNote();
            }}
            data-testid="task.time.log.note.retry"
          >
            {t('watching.retry')}
          </button>
        </span>
      )}
      {correctable && !editing && (
        // the row's menu (`RowMenu`): "Correct", and "Void" last, below a line, in red - never side by side (C13)
        <span className="flex flex-wrap items-center gap-2">
          <RowMenu
            name={t('watching.log.name', { duration, person, when })}
            items={[
              {
                id: 'correct',
                label: t('watching.log.correct'),
                title: t('watching.log.correct.label', { duration, when }),
                onSelect: () => setEditing(true),
                testId: 'task.time.log.correct',
              },
              {
                id: 'void',
                label: t('watching.void'),
                title: t('watching.void.label', { duration, when }),
                onSelect: () => setAsking(true),
                danger: true,
                testId: 'task.time.log.void',
              },
            ]}
            testId="task.time.log.menu"
          />
        </span>
      )}
      {asking && (
        <ActionDialog
          title={t('watching.void.confirm')}
          testId="task.time.void"
          confirmLabel={t('watching.void.confirm')}
          danger
          run={voidIt}
          errorText={() => <VoidRefusal text={refusal.current} />}
          onDone={() => {
            setAsking(false);
            // the row stays (a voided log is never removed) but loses its menu: the row itself takes the focus
            focusAfter(() => item.current);
          }}
          onClose={() => setAsking(false)}
        >
          <p className="text-sm" data-testid="task.time.void.question">
            {t('watching.void.question', { duration, person, when })}
          </p>
        </ActionDialog>
      )}
      {editing && (
        <LogForm
          row={row}
          replaces={log}
          replacedNote={note === null || note === 'locked' ? '' : note}
          onDone={(text, correction) => {
            say(text);
            setEditing(false);
            onChanged(correction);
            // the corrected log stays, replaced and without controls: its row takes the focus, never the body (where
            // the list no longer shows it, the list gives the focus to the correction's row: `RecentLogs`)
            focusAfter(() => item.current);
          }}
          onCancel={() => {
            setEditing(false);
            focusAfter(menuButton);
          }}
          testId="task.time.correct.form"
        />
      )}
      <LiveRegion text={said.text} round={said.round} testId="task.time.log.item.live" />
    </li>
  );
}
