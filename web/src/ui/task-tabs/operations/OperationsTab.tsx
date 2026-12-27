// Tab "Operations" of a task (06-web.md section 5.4, 03-api.md section 4.7): the ten newest operations of the task
// (`GET /v1/tasks/{task}/operations?limit=10`, new ones live from `operation` frames) as the design's card table -
// Operation (its type), State (ring and word), When (the kit's relative time, the exact time on demand) and the row
// menu - and "Show all {n}" with the hub's number, which leads to the page of all of them
// (`screens/task/OperationsScreen.tsx`). "Details" of the menu (`?op=<id>` on the page shown) opens the dialog with the
// operation's card (subject, facts, errors), who did it, the transitions (state, error code, the log time, device or
// hub), the decrypted parameters and the decrypted result (`GET /v1/operations/{id}` and the operation's events). An
// operation with a GitHub identity or a triggering human (ADR-078 section 6) says there "as <login>, triggered by
// <name>": the login from the identities the browser can open (a company account by its organization, else "another
// account"), the name from the members' profiles; both are rendered as text only.
//
// One selector builds the views of the task's operations (memoized per row and per operation's events), so a change
// renders only the changed rows. The detail's JSON is pretty-printed and clipped (`Clipped`, "Show more" and
// "Download"), built only while the detail is open.
import { Card } from '../../calm/Card';
import { Overview } from '../../calm/Overview';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { RowMenu } from '../../calm/RowMenu';
import { TimeLabel } from '../../calm/TimeLabel';
import { BUTTON } from '../../screens/task/look';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import type { I18n } from '../../../core/i18n';
import { prettyJson } from '../../../core/lists/text';
import {
  OPERATION_KINDS,
  loadOperation,
  loadOperations,
  OPERATIONS_FIRST,
  pullOperationEvents,
} from '../../../core/operations/load';
import {
  type OperationView,
  operationView,
  type ParamsBody,
  type Part,
  type ResultBody,
  selectOperation,
} from '../../../core/operations/view';
import type { ListPage } from '../../../core/org/pages';
import { isRecord } from '../../../core/registry';
import type { EventEntry, ScopeEvents } from '../../../core/store/slices/events';
import { newestFirst, type OperationRow } from '../../../core/store/slices/operations';
import { memoize } from '../../../core/store/selectors';
import type { StoreState } from '../../../core/store/store';
import { pullOnce } from '../../../core/tasks/pull';
import { CardBody, StateBadge, useTypeLabel } from '../../chat-items/operation/Card';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { Clipped } from '../../lists/Clipped';
import { Dialog } from '../../screens/members/Dialog';
import { type PagedList, usePagedList } from '../../screens/members/usePagedList';
import { useAppEnv } from '../../shell/context';
import { errorCode } from '../../shell/errors';
import type { TaskTabProps } from '../../registries/task-tabs';
import { useDeviceNames } from '../../screens/devices/labels';
import { useDirectory } from '../../screens/tasks/hooks';
import { IdentityName, useIdentities } from '../../settings/sections/github/identities';
import '../../../core/i18n/lazy/operations';
import '../../../core/i18n/lazy/identities';

/** "as <identity>, triggered by <name>" of an operation (module comment); nothing for an operation without either. */
function Attribution({ org, row }: { readonly org: string; readonly row: OperationRow }) {
  const { t } = useI18n();
  const directory = useDirectory(org, false);
  useIdentities();
  const identity = row.github_identity ?? null;
  const by = row.triggered_by ?? null;
  if (identity === null && by === null) return null;
  const name = by === null ? null : (directory.members.get(by) ?? t('identities.member.unknown'));
  return (
    <p className="text-xs text-gray-600" data-testid="operations.attribution">
      {identity !== null && (
        <>
          {t('identities.as')} <IdentityName id={identity} orgName={directory.orgName} />
        </>
      )}
      {identity !== null && name !== null && ', '}
      {name !== null && <span data-testid="operations.triggered-by">{t('identities.triggered-by', { name })}</span>}
    </p>
  );
}

/** How long the lists wait after a new operation before they read the hub's page and number again. */
export const OPERATIONS_DEBOUNCE_MS = 1000;

const KINDS: ReadonlySet<unknown> = new Set(OPERATION_KINDS);
const NO_EVENTS: readonly EventEntry[] = [];

/** The header an entry claims, as `operationView` reads it: the verified one, else the unchecked one. */
function claimed(entry: EventEntry): Readonly<Record<string, unknown>> {
  if (entry.status === 'verified') return entry.header!;
  return isRecord(entry.event) && isRecord(entry.event.header) ? entry.event.header : {};
}

/** The operation events of a scope by their operation (`ref`), built once per scope state. */
const eventsByOperation = memoize((scope: ScopeEvents): ReadonlyMap<string, readonly EventEntry[]> => {
  const index = new Map<string, EventEntry[]>();
  for (const entry of scope.entries.values()) {
    if (entry.status === 'pending' || entry.status === 'locked') continue;
    const header = claimed(entry);
    if (!KINDS.has(header.kind) || typeof header.ref !== 'string') continue;
    const list = index.get(header.ref);
    if (list === undefined) index.set(header.ref, [entry]);
    else list.push(entry);
  }
  return index;
});

const sameList = <T,>(a: readonly T[], b: readonly T[]): boolean =>
  a.length === b.length && a.every((item, i) => item === b[i]);

interface Built {
  readonly row: OperationRow;
  readonly events: readonly EventEntry[];
  readonly view: OperationView;
}

/**
 * The views of the operations of `task` in workgroup `wg`, newest first: the rows are filtered once per change of the
 * rows, a view is built again only when its row or its events changed, and the same array is returned while no view
 * changed (other tasks' operations do not re-render the tab).
 */
export function selectTaskOperations(wg: string, task: string): (state: StoreState) => readonly OperationView[] {
  const ownRows = memoize((rows: Readonly<Record<string, OperationRow>>) =>
    Object.values(rows)
      .filter((row) => row.task_id === task)
      .sort(newestFirst),
  );
  let built = new Map<string, Built>();
  let last: readonly OperationView[] = [];
  return (state) => {
    const scope = state.events[wg];
    const index = scope === undefined ? null : eventsByOperation(scope);
    const next = new Map<string, Built>();
    const views = ownRows(state.operations.rows).map((row) => {
      const events = index?.get(row.operation_id) ?? NO_EVENTS;
      const known = built.get(row.operation_id);
      const kept =
        known !== undefined && known.row === row && sameList(known.events, events)
          ? known
          : { row, events, view: operationView(events, row.operation_id, row) };
      next.set(row.operation_id, kept);
      return kept.view;
    });
    built = next;
    if (!sameList(views, last)) last = views;
    return last;
  };
}

function Json<T>({
  part,
  testId,
  pick,
  file,
  unverifiable,
}: {
  readonly part: Part<T>;
  readonly testId: string;
  readonly pick: (value: T) => unknown;
  /** File name of "Download". */
  readonly file: string;
  /** Message key of the unverifiable text. */
  readonly unverifiable: string;
}) {
  const { t } = useI18n();
  if (part.status === 'verified') return <VerifiedJson value={pick(part.value)} testId={testId} file={file} />;
  return (
    <p className="text-sm text-gray-500" data-testid={testId} data-status={part.status}>
      {part.status === 'unverifiable' ? t(unverifiable, { code: part.code }) : t('operations.detail.none')}
    </p>
  );
}

/** A decrypted value as indented JSON, clipped (a result may hold up to 1 MiB of text). */
function VerifiedJson({
  value,
  testId,
  file,
}: {
  readonly value: unknown;
  readonly testId: string;
  readonly file: string;
}) {
  const text = useMemo(() => prettyJson(value), [value]);
  return (
    <Clipped
      text={text}
      className="max-h-64 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-gray-100 bg-gray-50 p-4 font-mono text-xs text-gray-600"
      testId={testId}
      controls={testId}
      file={file}
    />
  );
}

const pickParams = (value: ParamsBody): unknown => value.params;
const pickResult = (value: ResultBody): unknown => (value.result !== null ? value.result : value.error);

function Detail({
  org,
  row,
  onClose,
}: {
  readonly org: string;
  readonly row: OperationRow;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const typeLabel = useTypeLabel();
  const deviceName = useDeviceNames([org]);
  const view = useStore(
    useMemo(() => selectOperation(row.wg_id, row.operation_id), [row.wg_id, row.operation_id]),
    app.store,
  );
  const transitions = useStore((state) => state.operations.transitions[row.operation_id] ?? null, app.store);
  const [failed, setFailed] = useState<string | null>(null);
  // the detail loads once per opened operation, not again for every newer row of it
  const first = useRef(row);
  useEffect(() => {
    let live = true;
    Promise.all([
      loadOperation(app.tasks, first.current.operation_id),
      pullOperationEvents(app.tasks, first.current),
    ]).catch((caught: unknown) => live && setFailed(errorCode(caught)));
    return () => {
      live = false;
    };
  }, [app]);
  return (
    <Dialog
      title={t('operations.detail.title', { type: typeLabel(view.type) })}
      testId="operations.detail"
      onClose={onClose}
    >
      <CardBody view={view} org={org} wg={row.wg_id} task={row.task_id} />
      <Attribution org={org} row={row} />
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="operations.detail.failed">
          {t('operations.detail.failed', { reason: error(failed).title })}
        </p>
      )}
      <h3 className="font-semibold">{t('operations.detail.transitions')}</h3>
      {transitions === null ? (
        <p className="text-sm" data-testid="operations.detail.loading">
          {t('operations.detail.loading')}
        </p>
      ) : (
        <ol className="flex flex-col gap-1 text-sm" data-testid="operations.transitions">
          {transitions.map((step) => (
            <li
              key={step.seq}
              className="flex flex-wrap items-center gap-2"
              data-testid="operations.transition"
              data-state={step.state}
            >
              <StateBadge state={step.state} />
              {Number.isNaN(Date.parse(step.at)) ? (
                <span>{step.at}</span>
              ) : (
                <TimeLabel at={Date.parse(step.at)} variant="log" testId="operations.transition.time" />
              )}
              <span className="text-gray-600">
                {step.by_id === null
                  ? t('operations.detail.by-hub')
                  : t('operations.detail.by-device', { device: deviceName(step.by_id) })}
              </span>
              {step.error_code !== null && <span className="text-red-800">{error(step.error_code).title}</span>}
            </li>
          ))}
        </ol>
      )}
      {row.retryable && <p className="text-sm">{t('operations.detail.retryable')}</p>}
      <h3 className="font-semibold">{t('operations.detail.params')}</h3>
      <Json
        part={view.params}
        testId="operations.detail.params"
        pick={pickParams}
        file="operation-params.json"
        unverifiable="operations.params.unverifiable"
      />
      <h3 className="font-semibold">{t('operations.detail.result')}</h3>
      <Json
        part={view.result}
        testId="operations.detail.result"
        unverifiable="operations.result.unverifiable"
        file="operation-result.json"
        pick={pickResult}
      />
      <button type="button" className={`${BUTTON} self-start`} onClick={onClose} data-testid="operations.detail.close">
        {t('operations.detail.close')}
      </button>
    </Dialog>
  );
}

/** When an operation was created: the kit's relative time with the exact time on demand; a time the browser cannot read
 *  as received. */
export function OperationTime({ at }: { readonly at: string }) {
  const ms = Date.parse(at);
  return Number.isNaN(ms) ? <span>{at}</span> : <TimeLabel at={ms} testId="operations.when" />;
}

/** Opens the operation `id` on the page shown (`?op=<id>`), null: closes it; the rest of the address stays. */
function useOpenOperation(): (id: string | null) => void {
  const location = useLocation();
  const navigate = useNavigate();
  return (id) => {
    const query = new URLSearchParams(location.search);
    if (id === null) query.delete('op');
    else query.set('op', id);
    navigate({ pathname: location.pathname, search: query.size === 0 ? '' : `?${query}` });
  };
}

/** The row menu of an operation: "Details" opens its dialog on the page shown (`?op=<id>`). */
export function OperationMenu({ view }: { readonly view: OperationView }) {
  const { t } = useI18n();
  const open = useOpenOperation();
  const typeLabel = useTypeLabel();
  return (
    <RowMenu
      name={typeLabel(view.type)}
      items={[
        {
          id: 'open',
          label: t('operations.open'),
          onSelect: () => open(view.id),
          testId: 'operations.open',
        },
      ]}
      testId="operations.menu"
    />
  );
}

/** The operation's name in its row: its type in words. */
export function OperationName({ view }: { readonly view: OperationView }) {
  const typeLabel = useTypeLabel();
  return (
    <span className="font-semibold text-gray-900" data-testid="operation.type">
      {typeLabel(view.type)}
    </span>
  );
}

/** The columns of the operations table, as the prototype's: Operation, State, When and the row menu. */
function columns(t: I18n['t']): readonly Column<OperationView>[] {
  return [
    {
      id: 'operation',
      header: t('operations.col.operation'),
      kind: 'title',
      cell: (view) => <OperationName view={view} />,
    },
    {
      id: 'state',
      header: t('operations.col.state'),
      kind: 'status',
      cell: (view) => <StateBadge state={view.state} />,
    },
    {
      id: 'when',
      header: t('operations.col.when'),
      kind: 'time',
      cell: (view) => <OperationTime at={view.row!.created_at} />,
    },
    { id: 'menu', header: t('operations.col.menu'), kind: 'menu', cell: (view) => <OperationMenu view={view} /> },
  ];
}

export const operationKey = (view: OperationView): string => view.id;
export const operationAttributes = (view: OperationView) => ({
  'data-testid': 'operations.item',
  'data-operation': view.id,
});
const rowKey = (row: OperationRow): string => row.operation_id;

export interface TaskOperationsList {
  /** The hub's list as it was read: its state, its next page and what failed. */
  readonly list: PagedList<OperationRow>;
  /** The operations of the read range with their newest state, and the ones that arrived live since; newest first. */
  readonly views: readonly OperationView[];
  /** The hub's number of all operations; null while none is read or when the hub names none. */
  readonly total: number | null;
  readonly again: () => void;
}

/** The newest operations of a task, `limit` per page of the hub. The range is read again after every reconnect
 *  (`round`) and, debounced, when a newer operation arrived live, so that the hub's number follows. */
export function useTaskOperations(org: string, wg: string, task: string, limit: number): TaskOperationsList {
  const { app } = useAppEnv();
  const live = useStore((state) => state.operations.round, app.store);
  const stored = useStore(
    useMemo(() => selectTaskOperations(wg, task), [wg, task]),
    app.store,
  );
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  const [total, setTotal] = useState<number | null>(null);
  const read = useCallback(
    async (before: string | null): Promise<ListPage<OperationRow>> => {
      const page = await loadOperations(app.tasks, task, limit, before);
      setTotal(page.total);
      return { rows: [...page.rows], nextBefore: page.next, truncated: false };
    },
    [app, task, limit],
  );
  const list = usePagedList(read, rowKey, `${live} ${round}`);
  useEffect(() => {
    pullOnce(app.tasks, org, wg, { kinds: OPERATION_KINDS, task }).catch(() => 0);
  }, [app, org, wg, task]);
  // the store may hold operations of the task the range has not reached (a card of the chat, an opened link)
  const last = list.more ? list.rows!.at(-1) : undefined;
  const views = useMemo(
    () => (last === undefined ? stored : stored.filter((view) => newestFirst(view.row!, last) <= 0)),
    [stored, last],
  );
  const newest = stored[0]?.id;
  const known = list.rows === null || newest === undefined || list.rows.some((row) => row.operation_id === newest);
  useEffect(() => {
    if (known) return;
    const timer = setTimeout(again, OPERATIONS_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [known, newest, again]);
  return { list, views, total, again };
}

/** The dialog of the operation the address opens (`?op=<id>`), also one no list has loaded: an older one, or the
 *  original of a duplicate, which may belong to another task of the workgroup (dedupe slots are per workgroup). */
export function OpenedOperation({ orgId }: { readonly orgId: string }) {
  const { app } = useAppEnv();
  const open = useOpenOperation();
  const opened = new URLSearchParams(useLocation().search).get('op');
  const row = useStore((state) => (opened === null ? null : (state.operations.rows[opened] ?? null)), app.store);
  const known = row !== null;
  useEffect(() => {
    if (opened !== null && !known) loadOperation(app.tasks, opened).catch(() => undefined);
  }, [app, opened, known]);
  if (row === null) return null;
  return <Detail key={row.operation_id} org={orgId} row={row} onClose={() => open(null)} />;
}

export function OperationsTab({ orgId, taskId }: TaskTabProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  // the tab is shown for a loaded task only (`TaskView`)
  const wg = useStore((state) => state.tasks.tasks[taskId]!.wg_id, app.store);
  const { list, views, total } = useTaskOperations(orgId, wg, taskId, OPERATIONS_FIRST);
  return (
    // the design's card "Operations": its title, the operations as its rows; no number beside the title, the
    // operations are read in pages (rule E-58)
    <Card title={t('operations.label')} titleId={`${taskId}-operations`} testId="operations">
      {list.code !== null && (
        <p role="alert" className="px-4 pb-4 text-sm text-red-800" data-testid="operations.failed">
          {t('operations.failed', { reason: error(list.code).title })}
        </p>
      )}
      {list.rows === null && list.code === null && (
        <p className="px-4 pb-4 text-sm text-gray-500" data-testid="operations.loading">
          {t('operations.loading')}
        </p>
      )}
      {list.rows !== null && views.length === 0 && (
        <p className="px-4 py-4 text-sm text-gray-500" data-testid="operations.empty">
          {t('operations.empty')}
        </p>
      )}
      {views.length > 0 && (
        <div className="px-4 pb-4">
          <Overview
            total={total}
            more={list.more}
            limit={OPERATIONS_FIRST}
            allTo={`/o/${encodeURIComponent(orgId)}/t/${encodeURIComponent(taskId)}/operations`}
            testId="operations.overview"
          >
            <div className="-mx-4">
              <ResponsiveTable
                label={t('operations.label')}
                columns={columns(t)}
                rows={views}
                getKey={operationKey}
                limit={OPERATIONS_FIRST}
                rowAttributes={operationAttributes}
                testId="operations.table"
              />
            </div>
          </Overview>
        </div>
      )}
      <OpenedOperation orgId={orgId} />
    </Card>
  );
}
