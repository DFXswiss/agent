// The shared parts of the status board's pages (ADR-906 sections 3 and 10; work package WM-20): the board of the address
// (`?board=`, else the topic's first board as the hub orders them), its sealed names and quick filters (`?qf=`), the
// query the quick filters switched on make, and the names of a column, a status and a lane. The board itself
// (`BoardScreen.tsx`), a column's full list (`BoardColumnScreen.tsx`) and the list of the lanes (`BoardLanesScreen.tsx`)
// read the same board with the same filters, so a link between them keeps `?board=` and `?qf=` (`boardSearch`).
import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { QueryProblem } from '../../../core/query/search';
import { loadTask, sendErrorCode } from '../../../core/tasks/send';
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
import { taskWords } from '../../../core/work/label';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';
import { useDirectory, useOrgView } from '../tasks/hooks';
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

/** The board the address names (`?board=`), else the first one the hub answers; null before the boards are read. */
export function chosenBoard(read: BoardsRead, asked: string | null): Board | null {
  if (read.status !== 'ready') return null;
  const boards = read.boards.boards;
  return boards.find((board) => board.id === asked) ?? boards[0]!;
}

/** The sealed profiles of the organization's boards, read again at every visit (only a reader who can open them gets
 *  any; every other reader sees the neutral names: invariant 16). */
export function useBoardProfile(org: string, board: string | null): BoardProfile | null {
  const { app } = useAppEnv();
  useEffect(() => {
    readBoardProfiles(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const profiles = useStore(
    useMemo(() => selectBoardProfiles(org), [org]),
    app.store,
  );
  return board === null ? null : (profiles.get(board) ?? null);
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

/** The key and title of an epic, read once where the store does not hold it. */
function EpicName({ epic }: { readonly epic: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const loading = t('tasks.title.loading');
  const row = useStore((state) => state.tasks.tasks[epic], app.store);
  useEffect(() => {
    if (row === undefined) void loadTask(app.tasks, epic).catch(() => undefined);
  }, [app, epic, row]);
  const words = useStore((state) => (row === undefined ? loading : taskWords(state, row, loading)), app.store);
  return <>{words}</>;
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

/** The quick filters of a board, the ones the address switches on (`?qf=`), the switch of one, and what they do. */
export function useQuickFilters(
  org: string,
  profile: BoardProfile | null,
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
  if (text === '') state = { kind: 'none' };
  else if (query.problem !== null) state = { kind: 'refused', reason: 'problem', problem: query.problem };
  else if (query.pending || query.names === null) state = { kind: 'pending' };
  // a board's figures are the hub's: a part the browser would evaluate (or an order) is never applied to them
  else if (query.part !== null) state = { kind: 'refused', reason: 'client', problem: null };
  else state = { kind: 'applied', query: query.hub };
  return { filters, on, toggle, state };
}

const NO_FILTERS: readonly QuickFilter[] = [];

/** The hub's `query` of a read under the filter state, `undefined` while it is not settled (the read waits). */
export function filterQuery(state: FilterState): string | null | undefined {
  if (state.kind === 'pending') return undefined;
  return state.kind === 'applied' ? state.query : null;
}

/** The search part of a link between the board's pages: the board and the quick filters of the address, and a lane. */
export function boardSearch(params: URLSearchParams, extra: Readonly<Record<string, string | null>> = {}): string {
  const next = new URLSearchParams();
  for (const key of ['board', 'qf']) {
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
