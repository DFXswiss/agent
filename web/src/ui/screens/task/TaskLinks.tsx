// The links of a task on the task page (ADR-455 section 4), inside the fields panel: the newest ten links of the task
// from both sides ("blocks", "is blocked by", "relates to", "duplicates", "is duplicated by"), with the other task's
// number and title, "Remove" for writers, and "Add link" – a kind and a task picked by its number or title among the
// tasks of the readable workgroups, also one not loaded yet (the search of the dashboard, `scan.ts`): it reads further
// pages by itself, with a pause before each one after its first step, until it found enough candidates or its text
// changes, and says how many tasks it searched; a read that failed offers "Try again" (`ScanStatus`). An older hub
// without the link routes answers 404: the section says the hub does not support links yet. Only the ten are asked for; "Show all {n}" with the hub's number leads to the
// page of every link (`LinksScreen.tsx`), which shows the same row.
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
  LINKS_PER_TASK,
  loadLinks,
  otherTask,
  removeLink,
  type TaskLink,
} from '../../../core/tasks/links';
import { selectTaskRows } from '../../../core/attention/view';
import type { StoreState } from '../../../core/store/store';
import { type FailedPulls, titleList, titles, titleUnread } from '../../../core/tasks/list';
import { loadOverview, type Overview, readableWorkgroups, selectOverview } from '../../../core/tasks/overview';
import { pagesKey } from '../../../core/tasks/pages';
import { loadTask, sendErrorCode } from '../../../core/tasks/send';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { formatNumber } from '../../../core/i18n';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { Overview as Preview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { TITLES_MS } from '../home/AttentionGroup';
import { useOrgView, useRowInfo, useTitles } from '../tasks/hooks';
import { keyedWords, useLabeler } from '../../work/TaskName';
import { useSearchScan } from '../tasks/scan';
import { useKeyLookup } from './work/useKeyLookup';
import { ScanStatus } from '../tasks/TaskTable';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/work';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';
const INPUT = 'min-h-11 min-w-0 rounded border border-gray-300 px-2';
/** Candidates shown at most while picking a task. */
export const CANDIDATES = 8;

type Loaded =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly links: Links };

const NO_LINKS: readonly TaskLink[] = [];

const NO_ROWS: readonly TaskRow[] = [];

const NONE_FAILED: FailedPulls = new Map();

/**
 * The number and title of a task row (the number alone while the title is not read). `pull`: pull the missing titles
 * of `rows` here (the candidates of "Add link"); a row of the links list does not, its list pulls them for the shown
 * links at once (`useLinkTitles`).
 */
export function useTaskNames(org: string, rows: readonly TaskRow[], pull = true): (row: TaskRow) => string {
  const { t } = useI18n();
  useTitles(pull ? rows : NO_ROWS);
  const info = useRowInfo(rows);
  // work management on: a task with a key is named by its key (ADR-906 section 2; WM-06)
  const labelOf = useLabeler(org);
  return useCallback(
    (row: TaskRow) => {
      const title = info.get(row.task_id)?.title;
      const text = title?.status === 'verified' ? title.text : t('ticketing.links.untitled');
      const numbered =
        row.number === undefined ? text : t('ticketing.links.numbered', { number: row.number, title: text });
      return keyedWords(labelOf(row), text, numbered);
    },
    [info, t, labelOf],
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
  const { t, error, locale } = useI18n();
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
  // until the number's task or a page of title matches is found, SCAN_PAGES pages at once and then one after each pause,
  // with the count of the tasks searched
  const number = /^#?(\d+)$/.exec(text.trim())?.[1] ?? null;
  const query = useMemo(
    () => ({ org: row.org_id, wgs, state: null, search: number === null ? text : '' }),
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
  // work management on: a key picks the task it names, resolved through the hub (WM-08; `work/useKeyLookup.ts`); off,
  // and for a reader without the organization key, a key is searched as any other text
  const lookup = useKeyLookup(row.org_id, text);
  const scan = useSearchScan(app.tasks, query, view, text.trim() !== '' && lookup.status === 'none', enough, true);
  const candidates = useMemo(
    () =>
      lookup.status === 'found'
        ? [lookup.row].filter((item) => item.task_id !== row.task_id)
        : lookup.status !== 'none'
          ? []
          : view.rows
              .filter((item) => item.task_id !== row.task_id)
              .filter((item) => number === null || numbered(item))
              .slice(0, CANDIDATES),
    [lookup, view.rows, row.task_id, number, numbered],
  );
  const name = useTaskNames(row.org_id, candidates);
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
          {lookup.status === 'none' && candidates.length === 0 && (
            <li
              className="text-sm text-gray-700"
              data-testid={scan.loading ? 'task.links.searching' : 'task.links.no-match'}
            >
              {t(scan.loading ? 'ticketing.links.searching' : 'ticketing.links.no-match')}
            </li>
          )}
          {/* a key: what its resolution answered (the same words for a key of no task and of one the reader cannot
              read, invariant 2) */}
          {lookup.status !== 'none' && (lookup.status !== 'found' || lookup.former || candidates.length === 0) && (
            <li className="text-sm text-gray-700" data-testid="task.links.key" data-state={lookup.status}>
              <span role="status">
                {lookup.status === 'resolving'
                  ? t('ticketing.links.searching')
                  : lookup.status === 'missed'
                    ? t(`work.key.${lookup.reason}`, { key: lookup.key })
                    : candidates.length === 0
                      ? t('ticketing.links.no-match')
                      : t('work.page.link.former', { key: lookup.key })}
              </span>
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
      {text.trim() !== '' && lookup.status === 'none' && <ScanStatus scan={scan} quiet={false} />}
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="task.links.error" data-code={code}>
          {code === 'conflict'
            ? t('ticketing.links.conflict')
            : code === 'link_quota'
              ? t('ticketing.links.quota', { max: formatNumber(LINKS_PER_TASK, locale) })
              : t('ticketing.links.failed', { reason: error(code).title })}
        </p>
      )}
    </div>
  );
}

/** Linked tasks read at a time, over the whole page (`limited`). */
export const LINKED_READS_AT_ONCE = 8;

let running = 0;
const waiting: (() => void)[] = [];

/** Runs `read` once fewer than LINKED_READS_AT_ONCE reads run; a finished read hands its turn to the next one. */
async function limited<T>(read: () => Promise<T>): Promise<T> {
  if (running < LINKED_READS_AT_ONCE) running += 1;
  else await new Promise<void>((resume) => waiting.push(resume));
  try {
    return await read();
  } finally {
    const next = waiting.shift();
    if (next === undefined) running -= 1;
    else next();
  }
}

/** What came of reading a linked task: it is known, the hub refuses it to this reader for good, or the read failed with
 *  a code and may succeed the next time. */
export type LinkedRead = 'known' | 'refused' | { readonly code: string };

/** The refusals that say this reader has no such task; every other failure is one of the moment. */
const REFUSED: ReadonlySet<string> = new Set(['not_found', 'forbidden']);

/** Reads a linked task that the store does not hold (at most LINKED_READS_AT_ONCE at a time); never throws. */
export async function readLinkedTask(app: ReturnType<typeof useAppEnv>['app'], task: string): Promise<LinkedRead> {
  if (app.store.getState().tasks.tasks[task] !== undefined) return 'known';
  try {
    await limited(() => loadTask(app.tasks, task));
    return 'known';
  } catch (failure) {
    const code = sendErrorCode(failure);
    return REFUSED.has(code) ? 'refused' : { code };
  }
}

/**
 * The row of a linked task, read once when its link is shown (only the rendered window reads, at most
 * LINKED_READS_AT_ONCE at a time); a task the user cannot read stays unnamed (null).
 */
function useLinkedRow(task: string): TaskRow | null {
  const { app } = useAppEnv();
  useEffect(() => {
    void readLinkedTask(app, task);
  }, [app, task]);
  return useStore((state: StoreState) => state.tasks.tasks[task] ?? null, app.store);
}

/** One link of the ten here and of the full list. */
export interface LinkItem {
  readonly link: TaskLink;
  readonly org: string;
  readonly writer: boolean;
  /** The link being removed, if any: every Remove waits meanwhile. */
  readonly removing: string | null;
  readonly onRemove: (link: string) => void;
}

export function LinkRow({ item }: RowProps<LinkItem>) {
  const { t } = useI18n();
  const { link } = item;
  const other = otherTask(link);
  const found = useLinkedRow(other);
  const rows = useMemo(() => (found === null ? NO_ROWS : [found]), [found]);
  // the title comes from the pull of the whole list (`useLinkTitles`), never a pull per row (ADR-086 section 1)
  const name = useTaskNames(item.org, rows, false);
  const side = t(`ticketing.link.${linkSide(link)}`);
  const otherName = found === null ? t('ticketing.links.unknown') : name(found);
  return (
    <>
      <span className="text-gray-700">{side}</span>
      <Link
        className="flex min-h-11 items-center text-blue-800 underline"
        to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(other)}`}
        data-testid="task.links.other"
      >
        {otherName}
      </Link>
      {item.writer && (
        <button
          type="button"
          className={BUTTON}
          // many "Remove" stand below each other: each names its link
          aria-label={t('ticketing.links.remove-named', { link: `${side} ${otherName}` })}
          disabled={item.removing !== null}
          aria-busy={item.removing === link.link_id}
          onClick={() => item.onRemove(link.link_id)}
          data-testid="task.links.remove"
        >
          {t(item.removing === link.link_id ? 'ticketing.links.removing' : 'ticketing.links.remove')}
        </button>
      )}
    </>
  );
}

export const linkKey = (item: LinkItem) => item.link.link_id;
export const sameLink = (a: LinkItem, b: LinkItem) =>
  a.link === b.link && a.org === b.org && a.writer === b.writer && a.removing === b.removing;
export const linkAttributes = (item: LinkItem) => ({
  className: 'flex flex-wrap items-center gap-2 text-sm',
  'data-testid': 'task.links.item',
  'data-side': linkSide(item.link),
  'data-task': otherTask(item.link),
});

/**
 * The titles of the linked tasks that are read (only the shown links read their task, `useLinkedRow`): pulled for all
 * of them at once when the list rests for `TITLES_MS`, like the lists of the start page – never a pull per row, which
 * with hundreds of links read the workgroup's title pages hundreds of times (ADR-086 section 1). The answer names the
 * workgroups whose titles the last pull could not read; another `attempt` pulls again. One pull reads a bounded number
 * of pages; with `onward` (a search, which needs every title) the next one follows after a pause while a title is
 * missing and the pulls get further back. One that gets no further - what it reads does not stay in the store - counts
 * as failed, so that the reader can try again.
 */
export function useLinkTitles(links: readonly TaskLink[], attempt = 0, onward = false): FailedPulls {
  const { app } = useAppEnv();
  const [failed, setFailed] = useState<FailedPulls>(NONE_FAILED);
  const ids = useMemo(() => links.map(otherTask), [links]);
  const select = useMemo(() => selectTaskRows(ids), [ids]);
  const rows = useStore(select, app.store);
  useEffect(() => {
    if (rows.length === 0) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const stopped = new Map<string, string>();
    // how far back the pulls got, by workgroup: only a pull that gets further is followed by another one, so they end
    const reached = new Map<string, number>();
    const pull = async (wanted: readonly TaskRow[]) => {
      for (const [wg, code] of await titles(app.tasks, wanted)) stopped.set(wg, code);
      if (!live) return;
      let left: readonly TaskRow[] = [];
      if (onward) {
        const state = app.store.getState();
        left = wanted.filter((row) => !stopped.has(row.wg_id) && titleUnread(state, row));
        for (const [wg, org] of new Map(left.map((row) => [row.wg_id, row.org_id]))) {
          // a title is unread only while the pages of its workgroup are not at their end (`titleUnread`), so there is a
          // place; without one the pull got no further, as nothing is below nothing
          const at = state.pages[pagesKey(titleList(org, wg))]?.before as number;
          if (at < (reached.get(wg) ?? Infinity)) reached.set(wg, at);
          else stopped.set(wg, 'unavailable');
        }
        left = left.filter((row) => !stopped.has(row.wg_id));
      }
      setFailed(stopped.size === 0 ? NONE_FAILED : new Map(stopped));
      if (left.length > 0) timer = setTimeout(() => void pull(left), TITLES_MS);
    };
    timer = setTimeout(() => void pull(rows), TITLES_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [app, rows, attempt, onward]);
  return failed;
}

/** "Remove" of a link: the one being removed (every Remove waits meanwhile) and the code of a refusal. */
export function useRemoveLink(task: string, onDone: () => void) {
  const { app } = useAppEnv();
  const [removing, setRemoving] = useState<string | null>(null);
  const [code, setCode] = useState<string | null>(null);
  const remove = async (link: string) => {
    setCode(null);
    setRemoving(link);
    try {
      await removeLink(app.tasks, task, link);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setRemoving(null);
      // read again also after a refusal: the link may be gone already (removed elsewhere) or still there
      onDone();
    }
  };
  return { removing, code, remove };
}

export function TaskLinks({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const [loaded, setLoaded] = useState<Loaded>({ status: 'loading' });
  const [round, setRound] = useState(0);
  const [adding, setAdding] = useState(false);
  const taskId = row.task_id;
  useEffect(() => {
    let live = true;
    loadLinks(app.tasks, taskId, OVERVIEW_LIMIT)
      .then((links) => live && setLoaded({ status: 'ready', links }))
      .catch((failure: unknown) => live && setLoaded({ status: 'error', code: sendErrorCode(failure) }));
    return () => {
      live = false;
    };
  }, [app, taskId, round]);
  const supported = loaded.status === 'ready' && loaded.links.supported;
  const read = loaded.status === 'ready' && loaded.links.supported ? loaded.links : null;
  // an older hub that ignores the limit answers more: ten are shown all the same
  const links = useMemo(() => read?.links.slice(0, OVERVIEW_LIMIT) ?? NO_LINKS, [read]);
  useLinkTitles(links);
  const { removing, code, remove } = useRemoveLink(taskId, () => setRound((value) => value + 1));
  return (
    <div className="flex flex-col gap-2 border-t border-gray-200 pt-4" data-testid="task.links">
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
      <section aria-labelledby={`${id}-heading`}>
        {links.length > 0 && (
          <Preview
            total={read!.total}
            more={read!.next !== null}
            allTo={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(taskId)}/links`}
            testId="task.links.overview"
          >
            <OverviewList
              label={t('ticketing.links.heading')}
              items={links.map((link): LinkItem => ({
                link,
                org: row.org_id,
                writer,
                removing,
                onRemove: (item) => void remove(item),
              }))}
              getKey={linkKey}
              Row={LinkRow}
              rowAttributes={linkAttributes}
              framed={false}
              testId="task.links.list"
            />
          </Preview>
        )}
      </section>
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
            setRound((value) => value + 1);
          }}
          onExisting={() => setRound((value) => value + 1)}
        />
      )}
    </div>
  );
}
