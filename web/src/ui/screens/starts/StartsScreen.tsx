// "Who started whom" (ADR-715, 06-web.md section 5.3a): the start tree of the sessions of an organization, from the
// agent or person that created each task over the task's main session down to every subagent. A line from a node down
// to a node below it means: the upper one started the lower one. Each session shows exactly its short ID, its model
// (colour and name), its start time and how many sessions or tasks it started; a task's main session also its title, a
// link to the task (whose tab "Sessions" is the tree of that one task, E-61) and the pin. The header names the time of
// the data and the number of sessions, in total and per model. Structure only: no prompt, no answer, no tool call.
//
// Data: one read of the hub (`core/sessions/starts.ts`, `loadStarts`), shown as it is with the hub's figures of the
// head (owner rule 2026-12-10); live: a session the read does not show or a changed model (`changedSince`) reads the
// tree again at most once per `RELOAD_MS` of the monitoring overview (one request, never one per session). A pin is
// stored on the hub for the person (E-50) and the tree is read again. The rows go through `WindowedList`
// (`starts.tree`), memoized on their content.
import '../../../core/i18n/lazy/starts';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { formatEventTime, formatNumber, localTimeZone } from '../../../core/i18n';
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

/** Rows shown at first, added per move, rendered at most. */
export const WINDOW = 100;
export const PAGE = 50;
export const MAX_ROWS = 200;

/** The colours of a model family: the left edge of the node and the badge (the badge always names the model). */
export const FAMILY: Readonly<Record<ModelFamily, { readonly edge: string; readonly badge: string }>> = {
  fable: { edge: 'border-l-purple-600', badge: 'bg-purple-100 text-purple-900' },
  opus: { edge: 'border-l-green-700', badge: 'bg-green-100 text-green-900' },
  sonnet: { edge: 'border-l-indigo-600', badge: 'bg-indigo-100 text-indigo-900' },
  haiku: { edge: 'border-l-amber-600', badge: 'bg-amber-100 text-amber-900' },
  other: { edge: 'border-l-gray-400', badge: 'bg-gray-100 text-gray-800' },
};

/** Indentation by `indentLevel` (static classes, `INDENT_LEVELS` + 1 entries); the line shows who started the row. */
const INDENT: readonly string[] = [
  '',
  'ml-4 border-l-2 border-gray-300 pl-4',
  'ml-8 border-l-2 border-gray-300 pl-4',
  'ml-12 border-l-2 border-gray-300 pl-4',
  'ml-16 border-l-2 border-gray-300 pl-4',
];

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
  a.onPin === b.onPin;

/** The model badge: colour and name, never colour alone. */
export function ModelBadge({ model }: { readonly model: string | null }) {
  const { t } = useI18n();
  const family = modelFamily(model);
  return (
    <span
      className={`rounded-full px-2 text-xs font-semibold ${FAMILY[family].badge}`}
      data-testid="starts.model"
      data-family={family}
    >
      {modelLabel(model) ?? t('starts.model.unknown')}
    </span>
  );
}

function StartTime({ at }: { readonly at: string }) {
  const { app } = useAppEnv();
  const { locale } = useI18n();
  return (
    <span className="text-xs text-gray-600" data-testid="starts.time">
      {formatEventTime(parseTime(at), { locale, timeZone: localTimeZone(), now: app.tasks.now() })}
    </span>
  );
}

function Started({ count }: { readonly count: number }) {
  const { t, locale } = useI18n();
  return count === 0 ? null : (
    <span className="text-xs text-gray-600" data-testid="starts.started" data-count={count}>
      {t('starts.started', { count: formatNumber(count, locale) })}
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
  return t('starts.origin.by', { name: personName(t, directory, origin.id) });
}

function Node({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const { node, depth } = item.row;
  const level =
    depth > INDENT_LEVELS ? (
      <span className="text-xs text-gray-600">{t('starts.level', { depth: String(depth) })}</span>
    ) : null;
  if (node.kind === 'origin') {
    const origin = node.origin;
    const session = origin.kind === 'session' ? origin.session : null;
    return (
      <div
        className={`inline-flex flex-wrap items-center gap-2 rounded-lg border border-l-4 border-gray-200 bg-white px-4 py-2 ${FAMILY[modelFamily(session?.model_id ?? null)].edge}`}
        data-testid="starts.origin"
        data-origin={origin.kind}
      >
        <b className="font-semibold">
          {origin.kind === 'agent' || origin.kind === 'user' ? (
            <NoName t={t} text={item.label} id={origin.id} testId="starts.origin.name" />
          ) : (
            item.label
          )}
        </b>
        {session !== null && (
          <>
            <code className="font-mono text-sm">{shortId(session.session_id)}</code>
            <ModelBadge model={session.model_id} />
            <StartTime at={session.created_at} />
          </>
        )}
        <Started count={node.children.length} />
        {level}
      </div>
    );
  }
  const session = node.session;
  const id = <code className="font-mono text-sm">{shortId(session.session_id)}</code>;
  const task = node.task;
  return (
    <div
      className={`inline-flex flex-wrap items-center gap-2 rounded-lg border border-l-4 border-gray-200 bg-white px-4 py-2 ${FAMILY[modelFamily(session.model_id)].edge}`}
      data-testid="starts.session"
      data-session={session.session_id}
    >
      {item.title !== null && task !== null && (
        <Link
          className="font-semibold text-blue-800 underline"
          to={`/o/${encodeURIComponent(item.org)}/t/${encodeURIComponent(task.task.task_id)}`}
          data-testid="starts.task"
        >
          {item.title}
        </Link>
      )}
      {node.role !== null && <b className="font-semibold">{t(ROLE[node.role])}</b>}
      {item.linked ? (
        <Link
          className="text-blue-800 underline"
          to={`/o/${encodeURIComponent(item.org)}/s/${encodeURIComponent(session.session_id)}`}
          data-testid="starts.link"
        >
          {id}
        </Link>
      ) : (
        id
      )}
      <ModelBadge model={session.model_id} />
      <StartTime at={session.created_at} />
      <Started count={node.children.length} />
      {level}
      {task !== null && (
        <button
          type="button"
          className="min-h-11 rounded-lg px-2 text-sm text-blue-800 hover:bg-gray-50 disabled:text-gray-500"
          aria-pressed={item.pinned}
          disabled={item.busy}
          onClick={() => item.onPin(task.task.task_id, !item.pinned)}
          data-testid="starts.pin"
          data-pinned={item.pinned}
        >
          {t(item.pinned ? 'starts.unpin' : 'starts.pin')}
        </button>
      )}
    </div>
  );
}

const attributes = (item: Item) => ({
  className: `py-1 ${INDENT[indentLevel(item.row.depth)]!}`,
  'data-testid': 'starts.node',
  'data-key': item.row.node.key,
  'data-depth': item.row.depth,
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
  const items = useMemo(() => {
    if (starts === null) return [];
    const listed = new Set(starts.tasks.map((item) => item.task.task_id));
    return tree.map((row): Item => {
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
      };
    });
  }, [starts, tree, info, org, t, directory, pinning.task, onPin, labelOf]);
  return (
    <main
      className="mx-auto flex w-full max-w-6xl flex-col gap-4 p-4 md:gap-6 md:p-6 lg:px-8"
      data-testid="starts.screen"
    >
      <h1 className="text-[26px] leading-8 font-bold tracking-tight">{t('starts.title')}</h1>
      <p className="text-sm text-gray-700">{t('starts.intro')}</p>
      <div className="flex flex-wrap items-center gap-4">
        <button
          type="button"
          className="min-h-11 rounded-lg border border-gray-300 bg-white px-4 text-sm hover:bg-gray-50"
          onClick={reload}
          data-testid="starts.reload"
        >
          {t('starts.reload')}
        </button>
      </div>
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
          <section className="flex flex-col gap-2" aria-label={t('starts.models')} data-testid="starts.header">
            <p className="text-sm text-gray-700" data-testid="starts.as-of">
              {t('starts.as-of', {
                time: formatEventTime(parseTime(starts.generatedAt), {
                  locale,
                  timeZone: localTimeZone(),
                  now: app.tasks.now(),
                }),
                count: formatNumber(starts.totals.sessions, locale),
              })}
            </p>
            <ul className="flex flex-wrap gap-4 text-sm" data-testid="starts.totals">
              {starts.totals.models.map((entry) => (
                <li
                  key={entry.model ?? ''}
                  className="flex items-center gap-2"
                  data-testid="starts.total"
                  data-model={entry.model ?? ''}
                  data-count={entry.count}
                >
                  <ModelBadge model={entry.model} />
                  <span>{formatNumber(entry.count, locale)}</span>
                </li>
              ))}
            </ul>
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
          </section>
          <section aria-label={t('starts.title')} className="overflow-x-auto">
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
