// The building blocks of every task list (06-web.md sections 5.1 and 5.1a; KOR-32): the rows of one or more
// workgroups merged newest activity first (`core/tasks/overview.ts`; one workgroup is the merge of one list), the error
// with a retry, the empty state given by the screen, and the state filter. Used by the task list of a workgroup and the
// task overview of the organization (the situation view shares the row's columns, `TaskEntry`, KOR-39).
//
// Volume (ADR-086 section 1): the rows are a `WindowedList` – at most `MAX_ROWS` rendered, newest first, "Load more"
// loads the next page on request only (no automatic infinite scroll). Titles and owners come from one selector for the
// list (`useRowInfo`); the rows are memoized on their content. The title search and "only mine" load at most
// `SCAN_PAGES` further pages per request and then say how many tasks were searched (`scan.ts`).
import { type ReactNode, useEffect, useId, useMemo, useRef } from 'react';
import { formatNumber } from '../../../core/i18n';
import type { ListId } from '../../../core/lists/ids';
import { TASK_STATES } from '../../../core/tasks/countdown';
import { selectCountsSignature } from '../../../core/tasks/counts';
import { byOverview, FIGURE_ORDERS, parseFilter } from '../../../core/tasks/filters';
import { PAGE_SIZE } from '../../../core/tasks/list';
import { clientFiltered, loadOverview, loadOverviewMore, selectOverview } from '../../../core/tasks/overview';
import { loadTaskFields, notUniqueTasks } from '../../../core/tasks/fields';
import { useNotUnique } from './fieldkit';
import { groupRows, selectGroupKeys } from '../../../core/tasks/grouping';
import { type ColumnFilter, sealedColumn } from '../../../core/tasks/table';
import { taskAssignee, taskTopic } from '../../../core/tasks/tickets';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList } from '../../lists/WindowedList';
import { knownPersonName, personName } from '../../names/names';
import { topicLabel, useTopicsOf } from './tickets';
import { useAppEnv } from '../../shell/context';
import { useNow } from '../../countdown/useNow';
import { useDirectories, useRowInfo, useTitles } from './hooks';
import { type SearchScan, useSearchScan } from './scan';
import { type GroupProps, GroupHeader } from './Grouping';
import { RowWindowNav, useRowWindow } from './RowWindow';
import { sameTaskItem, TaskItem, type TaskItemData, taskKey, taskRowAttributes } from './TaskItem';

/** The most rows rendered at once. */
export const MAX_ROWS = 200;
const NO_COLUMNS: readonly ColumnFilter[] = [];

export interface TaskTableProps {
  readonly org: string;
  /** The organizations of the rows (the task dashboard lists several, ADR-108; default `org` alone). */
  readonly orgs?: readonly string[];
  /** The windowed list this table is (`tasks.list` for a workgroup and home, `tasks.overview` for the overview). */
  readonly listId?: ListId;
  /** The workgroups to list (only ones the user can read). */
  readonly wgs: readonly string[];
  /** The hub filters as a list key (`core/tasks/filters.ts`: the state alone, or with the ticket fields; null: all). */
  readonly state: string | null;
  /** Only the tasks of this owner (null: everyone's). */
  readonly mine?: string | null;
  /** Title search (empty: none). */
  readonly search?: string;
  /** GitHub organisation and repository of the sealed `task.meta` (empty: any; ADR-107). */
  readonly githubOrg?: string;
  readonly githubRepo?: string;
  /** Filters of sealed columns in the browser (the dashboard's label filter, ADR-455; empty: none). */
  readonly columns?: readonly ColumnFilter[];
  /** "Only not unique" of the dashboard: just the tasks the agent tool counts as not unique (`useNotUnique`). */
  readonly notUnique?: boolean;
  /** Show the workgroup of each row (lists of several workgroups). */
  readonly showWorkgroup?: boolean;
  /** The grouping of the dashboard (ADR-455 section 5a; absent: one list). */
  readonly group?: GroupProps | null;
  /** What an empty list says. */
  readonly empty: ReactNode;
}

/**
 * Every loaded row in its groups (the counts of all of them), each group collapsible; a sliding window of `MAX_ROWS`
 * entries is rendered at a time (`useRowWindow`: a task in several groups is one entry in each; no loaded row is cut
 * off, "Previous"/"Next" move the window); "Load more" below loads further pages.
 */
function GroupedRows({
  group,
  items,
  more,
}: {
  readonly group: GroupProps;
  readonly items: readonly TaskItemData[];
  readonly more: ReactNode;
}) {
  const { app } = useAppEnv();
  const rows = useMemo(() => items.map((item) => item.row), [items]);
  const keys = useStore(
    useMemo(() => selectGroupKeys(rows, group.by), [rows, group.by]),
    app.store,
  );
  const groups = groupRows(items, group.by, (item) => keys.get(item.row.task_id)!, group.name);
  // the entries in the order shown (collapsed groups have none): one per group and task
  const entries = groups
    .filter((item) => !group.collapsed.includes(item.key))
    .flatMap((item) => item.rows.map((row) => `${item.key}|${row.row.task_id}`));
  const at = useRowWindow(entries.length, MAX_ROWS);
  const rendered = new Set(entries.slice(at.first, at.end));
  return (
    <div className="flex flex-col gap-3" data-testid="tasks.groups" data-group-by={group.by}>
      {groups.map(({ key, rows: members }) => {
        const collapsed = group.collapsed.includes(key);
        return (
          <section key={key} className="flex min-w-0 flex-col gap-1" data-testid="tasks.group.section" data-group={key}>
            <GroupHeader
              group={key}
              name={group.name(key)}
              count={members.length}
              collapsed={collapsed}
              onToggle={() => group.onToggle(key)}
            />
            {!collapsed && (
              <ul className="flex flex-col">
                {members
                  .filter((item) => rendered.has(`${key}|${item.row.task_id}`))
                  .map((item) => {
                    const { className, ...data } = taskRowAttributes(item);
                    return (
                      <li key={item.row.task_id} className={className} {...data}>
                        <TaskItem item={item} />
                      </li>
                    );
                  })}
              </ul>
            )}
          </section>
        );
      })}
      <RowWindowNav at={at} size={MAX_ROWS} testId="tasks.groups" />
      {more}
    </div>
  );
}

export function TaskTable({
  org,
  orgs,
  listId = 'tasks.list',
  wgs,
  state,
  mine = null,
  search = '',
  githubOrg = '',
  githubRepo = '',
  columns = NO_COLUMNS,
  notUnique = false,
  showWorkgroup = false,
  group = null,
  empty,
}: TaskTableProps) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const orgList = useMemo(() => orgs ?? [org], [orgs, org]);
  const directories = useDirectories(orgList);
  const topicsBy = useTopicsOf(orgList);
  const several = orgList.length > 1;
  // the same array while the workgroups are the same (the lists load again only when they or the state change)
  const wgsKey = JSON.stringify(wgs);
  const lists = useMemo(() => JSON.parse(wgsKey) as string[], [wgsKey]);
  const query = useMemo(
    () => ({ org, wgs: lists, state, mine, search, githubOrg, githubRepo, columns }),
    [org, lists, state, mine, search, githubOrg, githubRepo, columns],
  );
  const select = useMemo(() => selectOverview(query), [query]);
  const view = useStore(select, app.store);
  // "Only not unique" of the dashboard: the same set as the table's (`useNotUnique`)
  const { found, complete: scannedAll } = useNotUnique(view.rows, notUnique);
  const rows = useMemo(() => {
    if (!notUnique) return view.rows;
    const doubled = notUniqueTasks(found);
    return view.rows.filter((row) => doubled.has(row.task_id));
  }, [view.rows, notUnique, found]);
  const info = useRowInfo(rows);
  const now = useNow(true, 30_000);
  // the search and "only mine" need the titles and owners of every merged row, not only of the shown ones; a filter of
  // sealed columns and a grouping by labels or a field their `task.fields` (a grouping by topic, status, urgency or
  // person groups by the row itself and reads none)
  useTitles(view.merged);
  const groupedBySealed = group !== null && sealedColumn(group.by);
  useEffect(() => {
    if ((columns.length > 0 || groupedBySealed) && view.merged.length > 0) void loadTaskFields(app.tasks, view.merged);
  }, [app, columns, groupedBySealed, view.merged]);
  useEffect(() => {
    void loadOverview(app.tasks, lists, state);
  }, [app, lists, state]);
  // a list by overview of the open tasks loads again when a row of its workgroups appears or changes its state (a row
  // does not carry its attention record, so the store cannot move it between such lists itself; ADR-108)
  const selectSignature = useMemo(
    () => selectCountsSignature(byOverview(state) ? lists.join(',') : ''),
    [state, lists],
  );
  const signature = useStore(selectSignature, app.store);
  const seen = useRef(signature);
  useEffect(() => {
    if (signature === seen.current) return;
    seen.current = signature;
    void loadOverview(app.tasks, lists, state, true);
  }, [app, lists, state, signature]);
  useLiveReload(app.store, () => void loadOverview(app.tasks, query.wgs, query.state, true));
  const filtering = clientFiltered(query);
  const scan = useSearchScan(app.tasks, query, view, filtering);
  const unnamed = t('tasks.wg.unnamed');
  const unnamedOrg = t('home.org.unnamed');
  // the overview the list is filtered by: each row's state word stays in that counter's words (06-web.md section 4.0)
  const filter = parseFilter(state);
  const overview = filter.overview ?? null;
  // the consumption figures show only in a list ordered by one of them (ADR-477 section 4; the store keeps them)
  const figures = (FIGURE_ORDERS as readonly string[]).includes(filter.order ?? '');
  const items = useMemo(
    () =>
      rows.map((row): TaskItemData => {
        const { title, owner } = info.get(row.task_id)!;
        const assignee = taskAssignee(row);
        const topic = taskTopic(row);
        // the row's own organization (every listed workgroup belongs to one of `orgList`)
        const directory = directories.get(row.org_id)!;
        const wgName = directory.workgroups.get(row.wg_id) ?? unnamed;
        const orgName = directory.orgName ?? unnamedOrg;
        return {
          org: row.org_id,
          row,
          title,
          owner: knownPersonName(t, directory, owner) ?? null,
          workgroup: showWorkgroup ? (several ? `${orgName} · ${wgName}` : wgName) : null,
          now,
          assignee: assignee === null ? null : personName(t, directory, assignee),
          topic: topic === null ? null : topicLabel(t, topicsBy.get(row.org_id)!, topic),
          overview,
          figures,
        };
      }),
    [rows, info, directories, showWorkgroup, several, unnamed, unnamedOrg, now, t, topicsBy, overview, figures],
  );
  // "Load more" of the plain list; while filtering, "Search further" loads the next pages instead
  const paging = !filtering;
  return (
    <div className="flex flex-col gap-2" data-testid="tasks.table" aria-busy={view.busy || scan.loading}>
      {view.code !== null && (
        <div role="alert" className="flex items-center gap-2 text-red-800" data-testid="tasks.error">
          <span>{error(view.code).title}</span>
          <button
            type="button"
            className="min-h-11 underline"
            onClick={() => void loadOverview(app.tasks, view.failed, query.state)}
          >
            {t('tasks.reload')}
          </button>
        </div>
      )}
      {notUnique && scannedAll === false && (
        <p role="status" className="text-amber-800" data-testid="tasks.not-unique-unknown">
          {t('tasks.not-unique-unknown')}
        </p>
      )}
      {(view.status === 'loading' || (scan.loading && rows.length === 0)) && (
        <p className="text-gray-600" data-testid="tasks.list-loading">
          {t('tasks.loading')}
        </p>
      )}
      {view.status === 'ready' && view.code === null && rows.length === 0 && !scan.loading && (
        <div data-testid="tasks.empty">{empty}</div>
      )}
      {group === null ? (
        <WindowedList
          listId={listId}
          items={items}
          getKey={taskKey}
          Row={TaskItem}
          same={sameTaskItem}
          newest="start"
          page={PAGE_SIZE}
          maxRows={MAX_ROWS}
          testId="tasks.list"
          testIds={{ loadMore: 'tasks.more' }}
          rowAttributes={taskRowAttributes}
          hasMore={paging && view.binding !== null}
          loading={view.busy}
          onLoadMore={() => void loadOverviewMore(app.tasks, query)}
        />
      ) : (
        <GroupedRows
          group={group}
          items={items}
          more={
            paging &&
            view.binding !== null && (
              <button
                type="button"
                className="min-h-11 self-start rounded border border-gray-300 px-3 text-sm disabled:opacity-50"
                disabled={view.busy}
                onClick={() => void loadOverviewMore(app.tasks, query)}
                data-testid="tasks.more"
              >
                {t(view.busy ? 'lists.loading' : 'lists.load-more')}
              </button>
            )
          }
        />
      )}
      {filtering && view.status === 'ready' && view.code === null && <ScanStatus scan={scan} />}
    </div>
  );
}

/** How far a search went, with "Search further" while a list has a further page. */
export function ScanStatus({ scan }: { readonly scan: SearchScan }) {
  const { t, locale } = useI18n();
  if (!scan.hasMore || scan.loading) return null;
  const scanned = formatNumber(scan.scanned, locale);
  return (
    <div className="flex flex-wrap items-center gap-x-2 text-sm text-gray-700" data-testid="tasks.search.status">
      <p>
        {scan.total === null
          ? t('tasks.search.scanned', { scanned })
          : t('tasks.search.scanned-of', { scanned, total: formatNumber(scan.total, locale) })}
      </p>
      <button
        type="button"
        className="min-h-11 min-w-11 text-blue-800 underline"
        onClick={scan.searchFurther}
        data-testid="tasks.search.further"
      >
        {t('tasks.search.further')}
      </button>
    </div>
  );
}

/** The state filter of a task list. */
export function StateFilter({ value, onChange }: { value: string | null; onChange: (state: string | null) => void }) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={id} className="text-sm">
        {t('tasks.filter.label')}
      </label>
      <select
        id={id}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={value ?? ''}
        onChange={(event) => onChange(event.target.value === '' ? null : event.target.value)}
        data-testid="tasks.filter"
      >
        <option value="">{t('tasks.filter.all')}</option>
        {TASK_STATES.map((name) => (
          <option key={name} value={name}>
            {t(`tasks.state.${name}`)}
          </option>
        ))}
      </select>
    </div>
  );
}
