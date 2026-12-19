// "Who started whom" (ADR-715, 06-web.md section 5.3a): the start tree of the sessions of an organization, from the
// agent or person that created each task over the task's main session down to every subagent. A line from a node down
// to a node below it means: the upper one started the lower one. Each session shows exactly its short ID, its model
// (colour and name), its start time and how many sessions or tasks it started; a task's main session also its title, a
// link to the task (whose tab "Sessions" is the tree of that one task, E-61) and the pin. The header names the time of
// the data and the number of sessions, in total and per model. Structure only: no prompt, no answer, no tool call.
// The look is the DFX Work design's: one card per creator (initials, name, how many it started), a row per session
// with its disclosure, the title, the model as a word, the time and the count in mono, the pin in the row's menu.
//
// Data: one read of the hub (`core/sessions/starts.ts`, `loadStarts`), shown as it is with the hub's figures of the
// head (owner rule 2026-12-10); live: a session the read does not show or a changed model (`changedSince`) reads the
// tree again at most once per `RELOAD_MS` of the monitoring overview (one request, never one per session). A pin is
// stored on the hub for the person (E-50) and the tree is read again. The rows go through `WindowedList`
// (`starts.tree`), memoized on their content.
import '../../../core/i18n/lazy/starts';
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { exactTime, relativeTime } from '../../../core/calm/time';
import { formatClock, formatNumber, localTimeZone } from '../../../core/i18n';
import { parseTime } from '../../../core/encoding/time';
import { indentLevel, INDENT_LEVELS } from '../../../core/sessions/tree';
import { RELOAD_MS } from '../../../core/store/slices/monitoring';
import {
  changedSince,
  flattenStarts,
  loadStarts,
  type ModelFamily,
  modelFamily,
  modelLabel,
  type Origin,
  type SessionRole,
  SESSIONS_MAX,
  setPin,
  shortId,
  type StartRow,
  type StartSession,
  type Starts,
  startTree,
  TASKS_MAX,
} from '../../../core/sessions/starts';
import { taskNumber } from '../../../core/agents/name';
import type { Directory } from '../../../core/tasks/directory';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList } from '../../lists/WindowedList';
import { NoName, personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView, useRowInfo, useTitles } from '../tasks/hooks';
import { keyedWords, useLabeler } from '../../work/TaskName';
import { PAGE as PAGE_FRAME, PAGE_TITLE } from '../../calm/Page';
import { RowMenu } from '../../calm/RowMenu';
import { initials } from '../../work/Avatar';
import { BUTTON } from '../task/look';
import { WorkStateLabel } from '../tasks/WorkStateLabel';

/** Rows shown at first, added per move, rendered at most. */
export const WINDOW = 100;
export const PAGE = 50;
export const MAX_ROWS = 200;

/** The look of a model family's name (the DFX Work design: the model is a plain word, no coloured badge or edge; the
 *  family stays `data-family` of the word). */
export const FAMILY: Readonly<Record<ModelFamily, { readonly edge: string; readonly badge: string }>> = {
  fable: { edge: '', badge: 'text-gray-900' },
  opus: { edge: '', badge: 'text-gray-900' },
  sonnet: { edge: '', badge: 'text-gray-900' },
  haiku: { edge: '', badge: 'text-gray-900' },
  other: { edge: '', badge: 'text-gray-900' },
};

/** Indentation by `indentLevel` (static classes, `INDENT_LEVELS` + 1 entries): the creator and the tasks it started
 *  stand at the card's edge, each level of subagents 24 px further in, with the hairline that shows who started it. */
const INDENT: readonly string[] = [
  '',
  '',
  'ml-3 border-l border-gray-200 pl-3',
  'ml-9 border-l border-gray-200 pl-3',
  'ml-[60px] border-l border-gray-200 pl-3',
];

/** The disclosure of a row whose subtree can be hidden: a 44 px target with the design's triangle. */
function Disclosure(props: {
  readonly open: boolean;
  readonly label: string;
  readonly onToggle: () => void;
  readonly testId: string;
}) {
  return (
    <button
      type="button"
      className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-gray-500 hover:bg-gray-100"
      aria-expanded={props.open}
      aria-label={props.label}
      onClick={props.onToggle}
      data-testid={props.testId}
    >
      <svg viewBox="0 0 12 12" className="h-3 w-3" aria-hidden="true" focusable="false">
        <path d={props.open ? 'M1 3.5h10L6 9.5z' : 'M3.5 1v10L9.5 6z'} fill="currentColor" />
      </svg>
    </button>
  );
}

type Status =
  { readonly kind: 'loading' } | { readonly kind: 'ready' } | { readonly kind: 'error'; readonly code: string };

interface Item {
  readonly row: StartRow;
  readonly org: string;
  /** The task's title (or its fallback) on a task's main session, null on every other node. */
  readonly title: string | null;
  /** Whether a session node links to its session page (its task is one of the read's). */
  readonly linked: boolean;
  /** The text of a top node that is no session (`originLabel`; empty on every other node). */
  readonly label: string;
  readonly pinned: boolean;
  readonly busy: boolean;
  readonly onPin: (task: string, pinned: boolean) => void;
  /** The row opens a creator's card (its top) and ends it (its bottom): the cards of the design in one flat list. */
  readonly first: boolean;
  readonly last: boolean;
  /** Whether what the row started is shown (a row without children: true). */
  readonly open: boolean;
  readonly onToggle: (key: string) => void;
  /** The hub cut the read (`more` tasks or `sessionsCut`): a row's children may be missing, so no row says how many it
   *  started (rule E-58: never a figure of the client that undercounts). */
  readonly cut: boolean;
}

const key = (item: Item): string => item.row.node.key;

export const sameItem = (a: Item, b: Item): boolean =>
  a.row.node === b.row.node &&
  a.row.depth === b.row.depth &&
  a.org === b.org &&
  a.title === b.title &&
  a.linked === b.linked &&
  a.label === b.label &&
  a.pinned === b.pinned &&
  a.busy === b.busy &&
  a.onPin === b.onPin &&
  a.first === b.first &&
  a.last === b.last &&
  a.open === b.open &&
  a.onToggle === b.onToggle &&
  a.cut === b.cut;

/** The model in words (the design's plain word, never a coloured badge). */
export function ModelBadge({ model }: { readonly model: string | null }) {
  const { t } = useI18n();
  const family = modelFamily(model);
  return (
    <span
      className={`block max-w-full truncate whitespace-nowrap text-sm ${FAMILY[family].badge}`}
      title={modelLabel(model) ?? t('starts.model.unknown')}
      data-testid="starts.model"
      data-family={family}
    >
      {modelLabel(model) ?? t('starts.model.unknown')}
    </span>
  );
}

/** The start time relative to now (the design's lists), the exact time as its title. */
function StartTime({ at }: { readonly at: string }) {
  const { app } = useAppEnv();
  const { locale } = useI18n();
  const ms = parseTime(at);
  const options = { locale, timeZone: localTimeZone(), now: app.tasks.now() };
  return (
    <span
      className="whitespace-nowrap font-mono text-xs text-gray-500"
      title={exactTime(ms, options)}
      data-testid="starts.time"
    >
      {relativeTime(ms, options)}
    </span>
  );
}

/** What a row started in the design's words: "1 subagent", "3 subagents" (a creator: "started 15 tasks"). */
function Started({ count, tasks = false }: { readonly count: number; readonly tasks?: boolean }) {
  const { t, locale } = useI18n();
  const key = tasks ? 'starts.tasks' : 'starts.subagents';
  return count === 0 ? null : (
    <span className="whitespace-nowrap font-mono text-xs text-gray-500" data-testid="starts.started" data-count={count}>
      {t(count === 1 ? `${key}.one` : key, { count: formatNumber(count, locale) })}
    </span>
  );
}

/** The quiet facts at the right of a row: the model, the start time and what it started (on a phone a second line). */
function Meta(props: {
  readonly session: StartSession | null;
  readonly started: number;
  /** The task's state as ring and word (a task's main session); absent on every other row. */
  readonly state?: ReactNode;
}) {
  const { session, started } = props;
  // the columns of the design's rows from `md` (model, time, what it started, the state): fixed widths, so the rows of a
  // card line up as a table; on a phone the facts are the row's second line
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 max-md:basis-full max-md:pl-11 md:ml-auto md:flex-nowrap md:justify-end">
      <span className="min-w-0 max-w-40 md:w-28 md:text-right">
        {session !== null && <ModelBadge model={session.model_id} />}
      </span>
      <span className="md:w-[17ch] md:text-right">{session !== null && <StartTime at={session.created_at} />}</span>
      <span className="md:w-[13ch] md:text-right">
        <Started count={started} />
      </span>
      {props.state !== undefined && <span className="flex md:w-48 md:justify-end">{props.state}</span>}
    </span>
  );
}

/** The label of a creator's session at the top: an orchestrator, or a session that asked a person. */
const ROLE: Readonly<Record<SessionRole, string>> = {
  orchestrator: 'starts.origin.session',
  asking: 'starts.origin.asking',
};

/** The text of a top node: an agent or a person by the name the directory knows (`personName`, never an ID). */
function originLabel(
  t: (key: string, params?: Record<string, string>) => string,
  origin: Origin,
  directory: Directory,
) {
  if (origin.kind === 'unknown') return t('starts.origin.unknown');
  if (origin.kind === 'session') return t(ROLE[origin.role]);
  return personName(t, directory, origin.id);
}

function Node({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { node, depth } = item.row;
  const level =
    depth > INDENT_LEVELS ? (
      <span className="font-mono text-xs text-gray-500">{t('starts.level', { depth: String(depth) })}</span>
    ) : null;
  const toggle =
    node.children.length === 0 ? (
      <span className="h-11 w-11 shrink-0" aria-hidden="true" />
    ) : (
      <Disclosure
        open={item.open}
        label={t(item.open ? 'starts.collapse' : 'starts.expand')}
        onToggle={() => item.onToggle(node.key)}
        testId="starts.toggle"
      />
    );
  if (node.kind === 'origin') {
    const origin = node.origin;
    const session = origin.kind === 'session' ? origin.session : null;
    // the head of a creator's card: the initials in a circle, the name, how many it started, the disclosure
    return (
      <div
        className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 py-2"
        data-testid="starts.origin"
        data-origin={origin.kind}
      >
        <span
          className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gray-100 text-[11px] font-semibold text-gray-900"
          aria-hidden="true"
        >
          {initials(item.label)}
        </span>
        <span
          className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2"
          title={session === null ? undefined : session.session_id}
        >
          <b className="min-w-0 font-semibold [overflow-wrap:anywhere]">
            {origin.kind === 'agent' || origin.kind === 'user' ? (
              <NoName t={t} text={item.label} id={origin.id} testId="starts.origin.name" />
            ) : (
              item.label
            )}
          </b>
          {!item.cut && <Started count={node.children.length} tasks />}
        </span>
        {session !== null && <Meta session={session} started={0} />}
        {level}
        {toggle}
      </div>
    );
  }
  const session = node.session;
  const task = node.task;
  const sessionPath = `/o/${encodeURIComponent(item.org)}/s/${encodeURIComponent(session.session_id)}`;
  return (
    <div
      className={`flex min-h-11 min-w-0 flex-wrap items-center gap-x-2 rounded-lg ${INDENT[indentLevel(depth)]!}`}
      data-testid="starts.session"
      data-session={session.session_id}
    >
      {toggle}
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2">
        {item.title !== null && task !== null && (
          <Link
            className="min-w-0 font-semibold text-gray-900 hover:underline [overflow-wrap:anywhere]"
            to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(task.task.task_id)}`}
            data-testid="starts.task"
          >
            {item.title}
          </Link>
        )}
        {node.role !== null && <b className="font-semibold">{t(ROLE[node.role])}</b>}
        {/* a subagent's row: "Subagent", its session page (the ID only on hover: the design shows no ID) */}
        {task === null &&
          (item.linked ? (
            <Link
              className="font-semibold text-gray-900 hover:underline"
              to={sessionPath}
              title={session.session_id}
              data-testid="starts.link"
            >
              {t('starts.subagent')}
            </Link>
          ) : (
            <span className="font-semibold text-gray-900" title={session.session_id}>
              {t('starts.subagent')}
            </span>
          ))}
      </span>
      <Meta
        session={session}
        started={item.cut ? 0 : node.children.length}
        state={task === null ? undefined : <WorkStateLabel task={task.task.task_id} testId="starts.state" />}
      />
      {level}
      <span className="flex h-11 w-11 shrink-0 items-center justify-end">
        {task !== null && (
          <RowMenu
            name={item.title ?? shortId(session.session_id)}
            testId="starts.row"
            items={[
              {
                id: 'pin',
                label: t(item.pinned ? 'starts.unpin' : 'starts.pin'),
                disabled: item.busy,
                testId: 'starts.pin',
                onSelect: () => item.onPin(task.task.task_id, !item.pinned),
              },
              // the main session's page (its ID is the menu's, as the design keeps IDs out of the rows)
              ...(item.linked
                ? [
                    {
                      id: 'session',
                      label: t('starts.open-session'),
                      testId: 'starts.link',
                      onSelect: () => navigate(sessionPath),
                    },
                  ]
                : []),
            ]}
          />
        )}
      </span>
    </div>
  );
}

/** A row of the flat list as a part of its creator's card: the card's top with the creator, its bottom after the last
 *  row the creator started, the cards 16 px apart. */
const attributes = (item: Item) => ({
  className: `min-w-0 border-x border-gray-200 bg-white px-4 ${
    item.first ? 'rounded-t-xl border-t pt-2 [&:not(:first-child)]:mt-4' : ''
  } ${item.last ? 'rounded-b-xl border-b pb-2' : ''} ${
    // a task's row has the row menu, which opens beyond the row: no paint containment of the list's rows there
    item.row.node.kind === 'session' && item.row.node.task !== null ? '![content-visibility:visible]' : ''
  }`,
  'data-testid': 'starts.node',
  'data-key': item.row.node.key,
  'data-depth': item.row.depth,
  'data-pinned': item.pinned,
});

/**
 * Reads the tree once per org, and again on `reload()`; a newer read replaces an older one. `loadedAt` is when the last
 * read that ended (with an answer or a failure) was sent (client clock), null before.
 */
function useStarts(org: string) {
  const { app } = useAppEnv();
  const [state, setState] = useState<{
    readonly status: Status;
    readonly starts: Starts | null;
    readonly loadedAt: number | null;
  }>({ status: { kind: 'loading' }, starts: null, loadedAt: null });
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    const sentAt = app.tasks.now();
    loadStarts(app.tasks, org).then(
      (starts) => live && setState({ status: { kind: 'ready' }, starts, loadedAt: sentAt }),
      (failure: unknown) =>
        live &&
        setState((previous) => ({
          ...previous,
          status: { kind: 'error', code: sendErrorCode(failure) },
          loadedAt: sentAt,
        })),
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  return { ...state, reload };
}

/**
 * Reads the tree again for a session of a task the read did not list, at most once per `RELOAD_MS` after the last read
 * was sent - the window and the schedule of the monitoring overview for entities it does not list yet
 * (`core/store/slices/monitoring.ts`, `useLive` of `ui/screens/monitoring/view.tsx`); an organization with more tasks
 * than the read lists starts sessions in unlisted tasks all the time. Each read takes in the sessions the store held
 * when it was sent, so a session that is still unlisted afterwards does not ask again; every read that ended (also a
 * failed one) sets the timer again, so a session that arrived while a read ran, or a failed read, asks again.
 */
function useReadAgain(stale: boolean, loadedAt: number | null, reload: () => void, now: () => number) {
  useEffect(() => {
    if (!stale || loadedAt === null) return;
    const timer = setTimeout(reload, Math.max(0, loadedAt + RELOAD_MS - now()));
    return () => clearTimeout(timer);
  }, [stale, loadedAt, reload, now]);
}

export function StartsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t, locale, error } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const { status, starts, loadedAt, reload } = useStarts(org);
  const [pinning, setPinning] = useState<{ readonly task: string | null; readonly code: string | null }>({
    task: null,
    code: null,
  });
  const sessions = useStore((store) => store.tasks.sessions, app.store);
  // a session the read does not show (started since, also in a task created since) or a changed model: read again –
  // the page shows the hub's read, never a session of the live channel merged into it (owner rule 2026-12-10)
  useReadAgain(starts !== null && changedSince(starts, org, sessions), loadedAt, reload, app.tasks.now);
  const rows = useMemo(() => (starts === null ? [] : starts.tasks.map((item) => item.task)), [starts]);
  useTitles(rows);
  const info = useRowInfo(rows);
  const labelOf = useLabeler(org);
  const onPin = useCallback(
    (id: string, pinned: boolean) => {
      setPinning({ task: id, code: null });
      setPin(app.tasks, id, pinned).then(
        () => {
          setPinning({ task: null, code: null });
          reload();
        },
        (failure: unknown) => setPinning({ task: null, code: sendErrorCode(failure) }),
      );
    },
    [app, reload],
  );
  const tree = useMemo(() => (starts === null ? [] : flattenStarts(startTree(starts))), [starts]);
  // as the prototype: a creator's card starts open, what a session started (its subagents) starts closed; the person's
  // disclosures flip that (`flipped`, by the node's key)
  const [flipped, setFlipped] = useState<ReadonlySet<string>>(() => new Set());
  const isOpen = useCallback((row: StartRow) => (row.depth === 0) !== flipped.has(row.node.key), [flipped]);
  const onToggle = useCallback(
    (nodeKey: string) =>
      setFlipped((last) => {
        const next = new Set(last);
        if (!next.delete(nodeKey)) next.add(nodeKey);
        return next;
      }),
    [],
  );
  const shown = useMemo(() => {
    const rows: StartRow[] = [];
    let hiddenBelow: number | null = null;
    for (const row of tree) {
      if (hiddenBelow !== null && row.depth > hiddenBelow) continue;
      hiddenBelow = isOpen(row) ? null : row.depth;
      rows.push(row);
    }
    return rows;
  }, [tree, isOpen]);
  const items = useMemo(() => {
    if (starts === null) return [];
    const listed = new Set(starts.tasks.map((item) => item.task.task_id));
    // a cut read lists only part of the tree: no row counts what it started then (rule E-58)
    const cut = starts.more > 0 || starts.sessionsCut;
    return shown.map((row, index): Item => {
      const node = row.node;
      const main = node.kind === 'session' ? node.task : null;
      const title = main === null ? null : info.get(main.task.task_id)?.title;
      const number = main === null ? null : taskNumber(main.task);
      const origin = node.kind === 'origin' ? node.origin : null;
      return {
        row,
        org,
        title:
          main === null
            ? null
            : title?.status === 'verified'
              ? // work management on: the task's key before its title (ADR-906 section 2; WM-06)
                keyedWords(labelOf(main.task), title.text, title.text)
              : number === null
                ? t('starts.task.unnamed')
                : t('starts.task.untitled', { number: String(number) }),
        linked: node.kind === 'session' && listed.has(node.session.task_id),
        label: origin === null ? '' : originLabel(t, origin, directory),
        pinned: main !== null && main.pinned_at !== null,
        busy: main !== null && pinning.task === main.task.task_id,
        onPin,
        first: row.depth === 0,
        last: index === shown.length - 1 || shown[index + 1]!.depth === 0,
        open: isOpen(row),
        onToggle,
        cut,
      };
    });
  }, [starts, shown, isOpen, onToggle, info, org, t, directory, pinning.task, onPin, labelOf]);
  return (
    <main className={PAGE_FRAME} data-testid="starts.screen">
      {/* the design's head: the heading and "Reload", below the heading the quiet line of the data's time and the
          sessions in total and per model (mono, the model in words) */}
      <header className="flex min-w-0 flex-col gap-2 md:-mb-2" data-testid="starts.head">
        <div className="flex min-w-0 flex-wrap items-center gap-4">
          <h1 className={`${PAGE_TITLE} mr-auto`}>{t('starts.title')}</h1>
          <button type="button" className={BUTTON} onClick={reload} data-testid="starts.reload">
            {t('starts.reload')}
          </button>
        </div>
        {starts !== null && (
          <section
            className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 font-mono text-xs text-gray-500"
            aria-label={t('starts.models')}
            data-testid="starts.header"
          >
            <span data-testid="starts.as-of">
              {t('starts.as-of', {
                time: formatClock(parseTime(starts.generatedAt), {
                  locale,
                  timeZone: localTimeZone(),
                  now: app.tasks.now(),
                }),
                count: formatNumber(starts.totals.sessions, locale),
              })}
            </span>
            <ul className="contents" data-testid="starts.totals">
              {starts.totals.models.map((entry) => (
                <li
                  key={entry.model ?? ''}
                  className="flex items-center gap-2 before:content-['·']"
                  data-testid="starts.total"
                  data-model={entry.model ?? ''}
                  data-count={entry.count}
                >
                  <span data-testid="starts.model" data-family={modelFamily(entry.model)}>
                    {modelLabel(entry.model) ?? t('starts.model.unknown')}
                  </span>
                  <span>{formatNumber(entry.count, locale)}</span>
                </li>
              ))}
            </ul>
          </section>
        )}
      </header>
      {status.kind === 'error' && (
        <p role="alert" className="text-sm text-red-800" data-testid="starts.error" data-code={status.code}>
          {error(status.code).title}
        </p>
      )}
      {pinning.code !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="starts.pin.error">
          {t('starts.pin.failed', { error: error(pinning.code).title })}
        </p>
      )}
      {starts === null ? (
        status.kind === 'loading' && (
          <p className="text-sm text-gray-600" data-testid="starts.loading">
            {t('starts.loading')}
          </p>
        )
      ) : (
        <>
          {starts.more > 0 && (
            <p className="text-sm text-gray-600" data-testid="starts.more" data-count={starts.more}>
              {t('starts.more', { count: formatNumber(starts.more, locale), max: formatNumber(TASKS_MAX, locale) })}
            </p>
          )}
          {starts.sessionsCut && (
            <p className="text-sm text-gray-600" data-testid="starts.cut">
              {t('starts.cut', { max: formatNumber(SESSIONS_MAX, locale) })}
            </p>
          )}
          <section aria-label={t('starts.title')} className="min-w-0">
            <WindowedList
              listId="starts.tree"
              items={items}
              getKey={key}
              Row={Node}
              same={sameItem}
              newest="start"
              size={WINDOW}
              page={PAGE}
              maxRows={MAX_ROWS}
              as="ul"
              className="flex flex-col"
              rowHeight="sm"
              rowAttributes={attributes}
              testId="starts.tree"
              empty={
                <p className="text-sm text-gray-600" data-testid="starts.empty">
                  {t('starts.empty')}
                </p>
              }
            />
          </section>
        </>
      )}
    </main>
  );
}
