// The shared parts of the status board's pages (ADR-906 sections 3 and 10; work package WM-20): the board of the address
// (`?board=`, else the topic's first board as the hub orders them), its sealed names and quick filters (`?qf=`), the
// query the quick filters switched on make, and the names of a column, a status and a lane. The board itself
// (`BoardScreen.tsx`), a column's full list (`BoardColumnScreen.tsx`) and the list of the lanes (`BoardLanesScreen.tsx`)
// read the same board with the same filters, so a link between them keeps `?board=` and `?qf=` (`boardSearch`).
import { useEffect, useId, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { formatNumber, type Locale } from '../../../core/i18n';
import type { QueryProblem } from '../../../core/query/search';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import {
  type Board,
  type BoardProfile,
  columnName,
  loadBoards,
  NO_LANE,
  type QuickFilter,
  quickFilterText,
  readBoardProfiles,
  selectBoardProfiles,
  shownFilters,
  type Swimlane,
  type TopicBoards,
} from '../../../core/work/board';
import { isCategory, isUrgencyCode } from '../../../core/work/codes';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';
import { useTaskLabel } from '../../work/TaskName';
import { useEpic } from '../../work/useEpic';
import { useDirectory, useOrgView, useTitle, useTitles } from '../tasks/hooks';
import { useProblemText } from '../tasks/QueryBar';
import { useQuery } from '../tasks/useQuery';
import '../../../core/i18n/lazy/board';
import '../../../core/i18n/lazy/tickets';

/** The read of the boards of a topic. */
export type BoardsRead =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly boards: TopicBoards }
  | { readonly status: 'error'; readonly code: string };

/** The boards of a topic, read at every visit; `reload` reads them again after a failure. */
export function useTopicBoards(org: string, topic: string): { readonly read: BoardsRead; readonly reload: () => void } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<BoardsRead>({ status: 'loading' });
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadBoards(app.tasks, org, topic).then(
      (boards) => live && setRead({ status: 'ready', boards }),
      (failure: unknown) => live && setRead({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, topic, round]);
  return {
    read,
    reload: () => {
      setRead({ status: 'loading' });
      setRound((value) => value + 1);
    },
  };
}

/** The choice among the topic's boards (`?board=`), each by its name; a lane, a sprint and the quick filters are the
 *  board's own, so they go with the choice. The board and the backlog (WM-21) show it. */
export function BoardChoice({
  org,
  board,
  boards,
  testId = 'board.choice',
}: {
  readonly org: string;
  readonly board: Board;
  readonly boards: readonly Board[];
  readonly testId?: string;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const [params, setParams] = useSearchParams();
  const profiles = useStore(
    useMemo(() => selectBoardProfiles(org), [org]),
    app.store,
  );
  const nameOf = (item: Board) =>
    profiles.get(item.id)?.name ?? t(item.computed ? 'board.name.default' : 'board.name.unnamed');
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-xs font-medium text-theme-text-muted">
        {t('board.choice')}
      </label>
      <select
        id={id}
        className="min-h-11 min-w-0 max-w-full rounded border border-theme-border bg-theme-surface px-2 text-sm text-theme-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
        value={board.id}
        onChange={(event) => {
          const next = new URLSearchParams(params);
          next.set('board', event.target.value);
          next.delete('lane');
          next.delete('qf');
          next.delete('sprint');
          setParams(next);
        }}
        data-testid={testId}
      >
        {boards.map((item) => (
          <option key={item.id} value={item.id}>
            {nameOf(item)}
          </option>
        ))}
      </select>
    </div>
  );
}

/** The board the address names (`?board=`), else the first one the hub answers; null before the boards are read. */
export function chosenBoard(read: BoardsRead, asked: string | null): Board | null {
  if (read.status !== 'ready') return null;
  const boards = read.boards.boards;
  return boards.find((board) => board.id === asked) ?? boards[0]!;
}

/** The sealed profile of a board, read again at every visit (only a reader who can open it gets one; every other reader
 *  sees the neutral names: invariant 16), and whether this visit's read of the profiles has ended (`settled`), so a
 *  page knows whether a board without a profile has none or has not been read yet. */
export function useBoardProfile(
  org: string,
  board: string | null,
): { readonly profile: BoardProfile | null; readonly settled: boolean } {
  const { app } = useAppEnv();
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    const done = () => {
      if (live) setSettled(org);
    };
    readBoardProfiles(app.tasks, org).then(done, done);
    return () => {
      live = false;
    };
  }, [app, org]);
  const profiles = useStore(
    useMemo(() => selectBoardProfiles(org), [org]),
    app.store,
  );
  return { profile: board === null ? null : (profiles.get(board) ?? null), settled: settled === org };
}

/** The name of a board: its profile's, else the client's name of the computed default board or of a board without a
 *  readable profile. */
export function useBoardName(board: Board | null, profile: BoardProfile | null): string {
  const { t } = useI18n();
  if (board === null) return t('board.loading-name');
  return profile?.name ?? t(board.computed ? 'board.name.default' : 'board.name.unnamed');
}

/** The name of a status a board's map names: a category's default status by its category, an own status by its sealed
 *  name (a reader who cannot open it sees that it has none). */
export function useStatusName(org: string): (key: string) => string {
  const { t } = useI18n();
  const names = useWorkNames(org);
  return (key) =>
    isCategory(key) ? t(`tickets.status.${key}`) : (names?.statuses.get(key) ?? t('board.status.unnamed'));
}

/** The name of a column: its profile's, else the names of its statuses (`columnName`). */
export function useColumnName(org: string, profile: BoardProfile | null) {
  const statusName = useStatusName(org);
  return (column: { readonly id: string; readonly statuses: readonly string[] }) =>
    columnName(profile, column, statusName);
}

/** The name of a lane of a swimlane: the person, the epic (its key and title), the urgency, or the lane of the cards
 *  without a value. */
export function LaneName({
  org,
  swimlane,
  lane,
}: {
  readonly org: string;
  readonly swimlane: Swimlane;
  readonly lane: string;
}) {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null && swimlane === 'assignee');
  if (lane === NO_LANE) return <>{t(`board.lane.none.${swimlane}`)}</>;
  if (swimlane === 'assignee') return <>{personName(t, directory, lane)}</>;
  if (swimlane === 'urgency') return <>{isUrgencyCode(lane) ? t(`tickets.urgency.${lane}`) : lane}</>;
  return <EpicName epic={lane} />;
}

/** The key and title of an epic (`useEpic`: the store's row, else one read per sign-in and epic, never repeated); an
 *  epic the reader cannot read is named as such, with nothing of it (invariant 2). */
function EpicName({ epic }: { readonly epic: string }) {
  const { t } = useI18n();
  const read = useEpic(epic);
  if (read === null || read.status === 'loading') return <>{t('board.lane.epic.loading')}</>;
  if (read.status === 'unreadable') return <>{t('board.lane.epic.unreadable')}</>;
  return <EpicWords row={read.row} />;
}

function EpicWords({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const rows = useMemo(() => [row], [row]);
  useTitles(rows);
  const title = useTitle(row);
  // the key or handle as every part names a task (`TaskName.tsx`, the one place)
  const label = useTaskLabel(row);
  const key = label === null || label.kind === 'none' ? '' : label.text;
  if (title.status === 'verified') return <>{key === '' ? title.text : `${key} ${title.text}`}</>;
  if (title.status === 'missing') return <>{t('board.lane.epic.loading')}</>;
  return <>{key === '' ? t('board.lane.epic.nameless') : t('board.lane.epic.untitled', { key })}</>;
}

/** The number of cards of a lane, singular or plural (`board.lane.count.one`, `board.lane.count`). */
export function laneCount(t: (key: string, values?: Record<string, string>) => string, locale: Locale, count: number) {
  return count === 1 ? t('board.lane.count.one') : t('board.lane.count', { count: formatNumber(count, locale) });
}

/** What the quick filters switched on do to a read of the board. */
export type FilterState =
  /** None is switched on. */
  | { readonly kind: 'none' }
  /** Their query is being checked (the names it reads, the keys it writes). */
  | { readonly kind: 'pending' }
  /** Applied: the hub's part of their query. */
  | { readonly kind: 'applied'; readonly query: string | null }
  /** Not applied, with the reason: a part only the browser could evaluate, an order, or no query (`problem`). */
  | { readonly kind: 'refused'; readonly reason: 'client' | 'problem'; readonly problem: QueryProblem | null };

/** The quick filters of a board, the ones the address switches on (`?qf=`), the switch of one, and what they do. While
 *  the address names filters and the board's profile is not read yet (`settled`), they are being checked: no part of
 *  the board is read without them first. */
export function useQuickFilters(
  org: string,
  profile: BoardProfile | null,
  settled: boolean,
): {
  readonly filters: readonly QuickFilter[];
  readonly on: readonly string[];
  readonly toggle: (id: string) => void;
  readonly state: FilterState;
} {
  const [params, setParams] = useSearchParams();
  const { userId } = useOrgView(org);
  const filters = profile?.quickFilters ?? NO_FILTERS;
  const param = params.get('qf');
  const on = useMemo(() => shownFilters(param, filters), [param, filters]);
  const text = quickFilterText(filters, on);
  const query = useQuery(org, text, userId, text !== '');
  const toggle = (id: string) => {
    const next = new URLSearchParams(params);
    const chosen = on.includes(id) ? on.filter((item) => item !== id) : [...on, id];
    if (chosen.length === 0) next.delete('qf');
    else next.set('qf', chosen.join(','));
    setParams(next, { replace: true });
  };
  let state: FilterState;
  if (profile === null && !settled && param !== null && param !== '') state = { kind: 'pending' };
  else if (text === '') state = { kind: 'none' };
  else if (query.problem !== null) state = { kind: 'refused', reason: 'problem', problem: query.problem };
  else if (query.pending || query.names === null) state = { kind: 'pending' };
  // a board's figures are the hub's: a part the browser would evaluate (or an order) is never applied to them
  else if (query.part !== null) state = { kind: 'refused', reason: 'client', problem: null };
  else state = { kind: 'applied', query: query.hub };
  return { filters, on, toggle, state };
}

const NO_FILTERS: readonly QuickFilter[] = [];

/** Whether `FilterNotice` says something for the state. */
export const noticed = (state: FilterState): boolean => state.kind === 'pending' || state.kind === 'refused';

/** What the quick filters switched on do, when they are not simply applied: being checked, or not applied with the
 *  reason. The board and both of its lists say it (a list read without them shows every card or lane). */
export function FilterNotice({ state, id }: { readonly state: FilterState; readonly id?: string }) {
  const { t } = useI18n();
  const problem = useProblemText(state.kind === 'refused' ? state.problem : null);
  if (state.kind === 'pending') {
    return (
      <p id={id} className="text-sm text-theme-text-muted" role="status" data-testid="board.filters.pending">
        {t('board.filters.pending')}
      </p>
    );
  }
  if (state.kind !== 'refused') return null;
  return (
    <p
      id={id}
      className="text-sm text-theme-danger-text"
      role="status"
      data-testid="board.filters.refused"
      data-reason={state.reason}
    >
      {problem === null ? t('board.filters.client') : t('board.filters.problem', { problem })}
    </p>
  );
}

/** The change `next` of what a list read, for the pages of the address `of` alone: an answer that arrives after the list
 *  turned to another board or query, but before React ended the old read's effect, changes nothing. */
export const onlyOf =
  <T extends { readonly of: string }>(of: string, next: (was: T) => T) =>
  (was: T): T =>
    was.of === of ? next(was) : was;

/** The hub's `query` of a read under the filter state, `undefined` while it is not settled (the read waits). */
export function filterQuery(state: FilterState): string | null | undefined {
  if (state.kind === 'pending') return undefined;
  return state.kind === 'applied' ? state.query : null;
}

/** The search part of a link between the board's pages: the board, the sprint (WM-21) and the quick filters of the
 *  address, and a lane. */
export function boardSearch(params: URLSearchParams, extra: Readonly<Record<string, string | null>> = {}): string {
  const next = new URLSearchParams();
  for (const key of ['board', 'sprint', 'qf']) {
    const value = params.get(key);
    if (value !== null && value !== '') next.set(key, value);
  }
  for (const [key, value] of Object.entries(extra)) {
    if (value === null) next.delete(key);
    else next.set(key, value);
  }
  const text = next.toString();
  return text === '' ? '' : `?${text}`;
}
