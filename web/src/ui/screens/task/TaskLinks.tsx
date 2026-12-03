// The links of a task on the task page (ADR-455 section 4), inside the fields panel: every link of the task from both
// sides ("blocks", "is blocked by", "relates to", "duplicates", "is duplicated by"), newest first, with the other
// task's number and title, "Remove" for writers, and "Add link" – a kind and a task picked by its number or title
// among the tasks of the readable workgroups, also one not loaded yet (the bounded search of the dashboard, `scan.ts`,
// with the count of the tasks searched and "Search further"). An older hub without the link routes answers 404: the
// section says the hub does not support links yet.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  addLink,
  LINK_CHOICES,
  type LinkChoice,
  type LinkRequest,
  linkRequest,
  linkSide,
  type Links,
  loadLinks,
  otherTask,
  removeLink,
  type TaskLink,
} from '../../../core/tasks/links';
import type { StoreState } from '../../../core/store/store';
import { loadOverview, type Overview, readableWorkgroups, selectOverview } from '../../../core/tasks/overview';
import { loadTask, sendErrorCode } from '../../../core/tasks/send';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useOrgView, useRowInfo, useTitles } from '../tasks/hooks';
import { useSearchScan } from '../tasks/scan';
import { ScanStatus } from '../tasks/TaskTable';
import '../../../core/i18n/lazy/ticketing';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-3 text-sm disabled:opacity-50';
const INPUT = 'min-h-11 min-w-0 rounded border border-gray-300 px-2';
/** Candidates shown at most while picking a task. */
export const CANDIDATES = 8;

type Loaded =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly links: Links };

const NO_LINKS: readonly TaskLink[] = [];

/** The number and title of a task row (the number alone while the title is not read). */
function useTaskNames(rows: readonly TaskRow[]): (row: TaskRow) => string {
  const { t } = useI18n();
  useTitles(rows);
  const info = useRowInfo(rows);
  return useCallback(
    (row: TaskRow) => {
      const title = info.get(row.task_id)?.title;
      const text = title?.status === 'verified' ? title.text : t('ticketing.links.untitled');
      return row.number === undefined ? text : t('ticketing.links.numbered', { number: row.number, title: text });
    },
    [info, t],
  );
}

/** "Add link": the kind and the task (module comment). */
function AddLink({
  row,
  onAdded,
  onExisting,
  onCancel,
}: {
  readonly row: TaskRow;
  readonly onAdded: () => void;
  /** An equal link exists already: read the links again so it shows. */
  readonly onExisting: () => void;
  readonly onCancel: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const { state, userId } = useOrgView(row.org_id);
  const [choice, setChoice] = useState<LinkChoice>('relates');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const [kept, setKept] = useState<{ readonly key: string; readonly request: LinkRequest } | null>(null);
  const wgsKey = state === null || userId === null ? '' : readableWorkgroups(state, userId).join(',');
  const wgs = useMemo(() => (wgsKey === '' ? [] : wgsKey.split(',')), [wgsKey]);
  // a number (`12` or `#12`) picks the task of that number, any other text searches the titles – both over the task
  // lists of the readable workgroups with the bounded search of the dashboard (`scan.ts`): the pages are read further
  // until the number's task or a page of title matches is found, at most SCAN_PAGES pages per request, with the count
  // of the tasks searched and "Search further"
  const number = /^#?(\d+)$/.exec(text.trim())?.[1] ?? null;
  const query = useMemo(
    () => ({ org: row.org_id, wgs, state: null, mine: null, search: number === null ? text : '' }),
    [row.org_id, wgs, text, number],
  );
  const select = useMemo(() => selectOverview(query), [query]);
  const view = useStore(select, app.store);
  useEffect(() => {
    void loadOverview(app.tasks, wgs, null);
  }, [app, wgs]);
  const numbered = useMemo(
    () => (item: TaskRow) => number !== null && item.number === Number(number) && item.task_id !== row.task_id,
    [number, row.task_id],
  );
  const enough = useMemo(
    () => (number === null ? undefined : (found: Overview) => found.rows.some(numbered)),
    [number, numbered],
  );
  const scan = useSearchScan(app.tasks, query, view, text.trim() !== '', enough);
  const candidates = useMemo(
    () =>
      view.rows
        .filter((item) => item.task_id !== row.task_id)
        .filter((item) => number === null || numbered(item))
        .slice(0, CANDIDATES),
    [view.rows, row.task_id, number, numbered],
  );
  const name = useTaskNames(candidates);
  const link = async (other: TaskRow) => {
    setBusy(true);
    setCode(null);
    const key = `${other.task_id} ${choice}`;
    try {
      const request =
        kept?.key === key ? kept.request : linkRequest(app.tasks.now(), row.task_id, other.task_id, choice);
      setKept({ key, request });
      await addLink(app.tasks, request);
      onAdded();
    } catch (failure) {
      const refused = sendErrorCode(failure);
      setCode(refused);
      // an equal link exists already (`409 conflict`): not retried, the existing one is shown
      if (refused === 'conflict') onExisting();
      // the link ID belongs to another link (`409 id_conflict`): the next attempt is a new link with a new ID
      if (refused === 'id_conflict') setKept(null);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex flex-col gap-2" data-testid="task.links.add">
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-kind`} className="text-xs text-gray-700">
            {t('ticketing.links.kind')}
          </label>
          <select
            id={`${id}-kind`}
            className={INPUT}
            value={choice}
            disabled={busy}
            onChange={(event) => setChoice(event.target.value as LinkChoice)}
            data-testid="task.links.kind"
          >
            {LINK_CHOICES.map((item) => (
              <option key={item} value={item}>
                {t(`ticketing.link.${item}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="flex min-w-40 flex-1 flex-col gap-1">
          <label htmlFor={`${id}-task`} className="text-xs text-gray-700">
            {t('ticketing.links.task')}
          </label>
          <input
            id={`${id}-task`}
            type="search"
            className={INPUT}
            value={text}
            placeholder={t('ticketing.links.task.placeholder')}
            disabled={busy}
            onChange={(event) => setText(event.target.value)}
            data-testid="task.links.search"
          />
        </div>
        <button type="button" className={BUTTON} disabled={busy} onClick={onCancel} data-testid="task.links.cancel">
          {t('ticketing.value.cancel')}
        </button>
      </div>
      {text.trim() !== '' && (
        <ul className="flex flex-col gap-1" data-testid="task.links.candidates" aria-busy={scan.loading}>
          {candidates.length === 0 && (
            <li
              className="text-sm text-gray-700"
              data-testid={scan.loading ? 'task.links.searching' : 'task.links.no-match'}
            >
              {t(scan.loading ? 'ticketing.links.searching' : 'ticketing.links.no-match')}
            </li>
          )}
          {candidates.map((item) => (
            <li key={item.task_id}>
              <button
                type="button"
                className="min-h-11 w-full rounded border border-gray-200 px-2 text-left text-sm hover:bg-gray-50 disabled:opacity-50"
                disabled={busy}
                onClick={() => void link(item)}
                data-testid="task.links.candidate"
                data-task={item.task_id}
              >
                {name(item)}
              </button>
            </li>
          ))}
        </ul>
      )}
      {text.trim() !== '' && <ScanStatus scan={scan} />}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.links.error" data-code={code}>
          {code === 'conflict' || code === 'link_quota'
            ? t(`ticketing.links.${code === 'conflict' ? 'conflict' : 'quota'}`)
            : t('ticketing.links.failed', { reason: error(code).title })}
        </p>
      )}
    </div>
  );
}

/** Linked tasks read at a time (`useLinkedRows`). */
export const LINKED_READS_AT_ONCE = 8;

/**
 * The rows of the linked tasks (loaded once each, at most 8 reads at a time; a task the user cannot read stays
 * unnamed).
 */
function useLinkedRows(ids: readonly string[]): readonly TaskRow[] {
  const { app } = useAppEnv();
  const key = ids.join(',');
  useEffect(() => {
    let live = true;
    const missing = (key === '' ? [] : key.split(',')).filter(
      (task) => app.store.getState().tasks.tasks[task] === undefined,
    );
    void (async () => {
      for (let start = 0; live && start < missing.length; start += LINKED_READS_AT_ONCE) {
        const batch = missing.slice(start, start + LINKED_READS_AT_ONCE);
        await Promise.all(batch.map((task) => loadTask(app.tasks, task).catch(() => null)));
      }
    })();
    return () => {
      live = false;
    };
  }, [app, key]);
  const select = useMemo(() => selectRows(key), [key]);
  return useStore(select, app.store);
}

/**
 * A selector of the stored rows of the task IDs in `key` (joined by commas; unknown ones left out): the same array while
 * the rows are the same. Create it once per key.
 */
export function selectRows(key: string): (state: StoreState) => readonly TaskRow[] {
  let last: readonly TaskRow[] = [];
  return (state) => {
    const next = (key === '' ? [] : key.split(',')).flatMap((task) => state.tasks.tasks[task] ?? []);
    if (next.length !== last.length || next.some((item, index) => item !== last[index])) last = next;
    return last;
  };
}

export function TaskLinks({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const [loaded, setLoaded] = useState<Loaded>({ status: 'loading' });
  const [round, setRound] = useState(0);
  const [adding, setAdding] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const taskId = row.task_id;
  useEffect(() => {
    let live = true;
    loadLinks(app.tasks, taskId)
      .then((links) => live && setLoaded({ status: 'ready', links }))
      .catch((failure: unknown) => live && setLoaded({ status: 'error', code: sendErrorCode(failure) }));
    return () => {
      live = false;
    };
  }, [app, taskId, round]);
  const supported = loaded.status === 'ready' && loaded.links.supported;
  const links = loaded.status === 'ready' && loaded.links.supported ? loaded.links.links : NO_LINKS;
  const others = useLinkedRows(links.map(otherTask));
  const name = useTaskNames(others);
  // the link being removed: its button shows it and every Remove waits (no second click while it runs)
  const [removing, setRemoving] = useState<string | null>(null);
  const remove = async (link: string) => {
    setCode(null);
    setRemoving(link);
    try {
      await removeLink(app.tasks, taskId, link);
      setRound((value) => value + 1);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setRemoving(null);
    }
  };
  return (
    <div className="flex flex-col gap-2 border-t border-gray-200 pt-3" data-testid="task.links">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id={`${id}-heading`} className="text-sm font-semibold">
          {t('ticketing.links.heading')}
        </h3>
        {writer && supported && !adding && (
          <button type="button" className={BUTTON} onClick={() => setAdding(true)} data-testid="task.links.open">
            {t('ticketing.links.add')}
          </button>
        )}
      </div>
      {loaded.status === 'loading' && (
        <p className="text-sm text-gray-600" data-testid="task.links.loading">
          {t('ticketing.links.loading')}
        </p>
      )}
      {loaded.status === 'error' && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.links.load-error" data-code={loaded.code}>
          {t('ticketing.links.load-failed', { reason: error(loaded.code).title })}
        </p>
      )}
      {loaded.status === 'ready' && !supported && (
        <p className="text-sm text-gray-700" data-testid="task.links.unsupported">
          {t('ticketing.links.unsupported')}
        </p>
      )}
      {supported && links.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="task.links.empty">
          {t('ticketing.links.empty')}
        </p>
      )}
      {links.length > 0 && (
        <ul className="flex flex-col gap-1" aria-labelledby={`${id}-heading`}>
          {links.map((link) => {
            const other = otherTask(link);
            const found = others.find((item) => item.task_id === other);
            return (
              <li
                key={link.link_id}
                className="flex flex-wrap items-center gap-2 text-sm"
                data-testid="task.links.item"
                data-side={linkSide(link)}
                data-task={other}
              >
                <span className="text-gray-700">{t(`ticketing.link.${linkSide(link)}`)}</span>
                <Link
                  className="flex min-h-11 items-center text-blue-800 underline"
                  to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(other)}`}
                  data-testid="task.links.other"
                >
                  {found === undefined ? t('ticketing.links.unknown') : name(found)}
                </Link>
                {writer && (
                  <button
                    type="button"
                    className={BUTTON}
                    disabled={removing !== null}
                    aria-busy={removing === link.link_id}
                    onClick={() => void remove(link.link_id)}
                    data-testid="task.links.remove"
                  >
                    {t(removing === link.link_id ? 'ticketing.links.removing' : 'ticketing.links.remove')}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.links.remove-error" data-code={code}>
          {t('ticketing.links.remove-failed', { reason: error(code).title })}
        </p>
      )}
      {adding && (
        <AddLink
          row={row}
          onCancel={() => setAdding(false)}
          onAdded={() => {
            setAdding(false);
            setRound(round + 1);
          }}
          onExisting={() => setRound(round + 1)}
        />
      )}
    </div>
  );
}
