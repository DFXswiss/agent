// The backlog of a topic (ADR-906 sections 4 and 10; work package WM-21): the view `backlog` of the topic shell, route
// `/o/:org/topics/:topic/backlog`. The hub computes it (`core/work/sprints.ts`, `GET …/boards/{board}/backlog`): for a
// stored Scrum board the sprints that take tasks - the active one first, then the planned ones by number - each with the
// hub's count and estimate and its first five tasks by rank, then the backlog proper with its first ten; for every other
// board the tasks not yet begun. The page counts nothing of its own and shows them as a calm page (ADR-796):
//
// - **The board** - the topic's boards as the hub orders them; with several a choice (`?board=`, the board's own,
//   `board/parts.tsx`). "Board" leads back to the board of the same address.
// - **The sprints** - each by its name (its sealed `sprint.profile`, else its number), its state and days, the hub's
//   count and estimate in the board's unit, and its goal. The page shows the first sprint (the active one, else the
//   first planned one) open, and of the further ones (at most 19, the hub's bound of 20) one at a time through the
//   choice "Further sprints", closed until opened or until a task is moved into it (C6); a sprint shows its first three
//   tasks, "Show all" the rest. Its health is the board's (its one place). A task is one line where the page is wide
//   enough, and a sprint's goal, acts and "Show all" share its heading line (C2: the fullest backlog fits its height).
// - **Planning** (a member of the organization, D-906-2) - "Create sprint" (a name and a goal, both optional: the hub
//   numbers the sprint, the name is sealed), "Start sprint" (its days) while the board has no active sprint, "Complete
//   sprint" (its open tasks to a planned sprint or the backlog; the page says how many the hub moved) and "Archive" of a
//   planned sprint (its tasks go to the backlog; nothing is deleted, E-66). A dialog that saw a refusal or a lost answer
//   has the backlog read again when it closes, so the sprint shows the state the hub holds now.
// - **Moving a task** (a writer of the task's workgroup): the shared drag and drop of WM-06 - the handle or "Move to …"
//   plans a task into a sprint or the backlog (one write of its fields), the arrows move it up or down (its rank). The
//   task holds its drop place with the pending mark until the hub answered, then the backlog is read again; a refusal
//   stands beside the task in words (a full sprint, a sub-task that follows its parent, a sprint that no longer takes
//   tasks).
// - "Show all" leads to the full list of a part (`BacklogPartScreen.tsx`).
//
// The view belongs to work management, as the shell (`WORK_ROUTE`); with the switch off the address is no page.
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { uuid7 } from '../../../core/encoding/ids';
import { formatNumber } from '../../../core/i18n';
import { HubError } from '../../../core/net/signedFetch';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { sendErrorCode } from '../../../core/tasks/send';
import { type Board, isRankTarget, rankOf, rankTarget, scrumBoard } from '../../../core/work/board';
import { rankTask, selectRowsOf } from '../../../core/work/children';
import { isPending, refusalOf } from '../../../core/work/dnd';
import { formatDay } from '../../../core/work/days';
import { taskWords } from '../../../core/work/label';
import { ownTypeId } from '../../../core/work/naming';
import {
  archiveSprint,
  type Backlog,
  type BacklogSprint,
  checkedGoal,
  checkedSprintName,
  completeSprint,
  createSprint,
  followsParent,
  loadBacklog,
  planTask,
  pointsOf,
  type Sprint,
  SPRINT_GOAL_MAX,
  SPRINT_NAME_MAX,
  sprintDaysProblem,
  sprintRefusal,
  SPRINTS_OPEN_MAX,
  startSprint,
  writeSprintProfile,
} from '../../../core/work/sprints';
import { selectOwnType } from '../../../core/work/types';
import { Info, InfoField } from '../../calm/Info';
import { Page, PageHead } from '../../calm/Page';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import {
  Announcer,
  type DragDrop,
  DragHandle,
  DROP_OVER,
  dropZone,
  MoveMenu,
  PendingMark,
  Refusal,
  refusalText,
  useDragDrop,
} from '../../work/DragDrop';
import { TaskKey } from '../../work/TaskName';
import { TicketParts } from '../../work/TicketParts';
import { chosenBoard, useBoardName, useBoardProfile, useTopicBoards, BoardChoice } from '../board/parts';
import { PRIMARY } from '../task/look';
import { useDirectory, useOrgView, useTitle, useTitles } from '../tasks/hooks';
import { useTopicView } from '../topics/context';
import { INPUT } from '../work-config/parts';
import { taskCount, unitFigure, usePlanner, useSprintNames } from './parts';
import '../../../core/i18n/lazy/backlog';
import '../../../core/i18n/lazy/board';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/work';

/** The drop target of the backlog proper (a sprint is its ID). */
export const BACKLOG = 'backlog';

/** The sprints the backlog shows by themselves: the first one (the active one, else the first planned one); every
 *  further one shows through the choice "Further sprints", one at a time (calm page C2 with the hub's twenty). */
export const SPRINTS_LEAD = 1;

/** The tasks a sprint shows on the backlog: its first three by rank; "Show all" leads to its full list (C2). */
export const SPRINT_TASKS_SHOWN = 3;

/** The page's sentence why "Start sprint" is off while the board has an active sprint (as "Create sprint" says its own
 *  at the most sprints); each such button names it. */
const START_ACTIVE = 'backlog-start-active';

/** The sprints shown so far, with the ones of `backlog` (each in its newest form). */
function sprintsSeen(was: ReadonlyMap<string, Sprint>, backlog: Backlog): ReadonlyMap<string, Sprint> {
  const next = new Map(was);
  for (const item of backlog.sprints) next.set(item.sprint.id, item.sprint);
  return next;
}

/** The address of a part's full list (`BacklogPartScreen.tsx`), with the board of the address. */
export function partPath(org: string, topic: string, sprint: string | null, params: URLSearchParams): string {
  const base = `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/backlog`;
  const board = params.get('board');
  const search = board === null || board === '' ? '' : `?board=${encodeURIComponent(board)}`;
  return `${base}/${sprint === null ? 'tasks' : `sprints/${encodeURIComponent(sprint)}`}${search}`;
}

/** What the backlog is: being read (with the answer before, kept while a read runs), read, or failed. */
type BacklogRead =
  | { readonly status: 'loading'; readonly backlog: Backlog | null }
  | { readonly status: 'ready'; readonly backlog: Backlog }
  | { readonly status: 'error'; readonly code: string; readonly backlog: Backlog | null };

/** The backlog of a board, read at every visit and again after each write. */
function useBacklogRead(
  org: string,
  board: string,
): { readonly read: BacklogRead; readonly reload: () => Promise<void> } {
  const { app } = useAppEnv();
  const [read, setRead] = useState<BacklogRead>({ status: 'loading', backlog: null });
  // the ticket of the newest read: an older read answered after a newer one writes nothing
  const newest = useRef(0);
  const reload = useCallback(async () => {
    newest.current += 1;
    const ticket = newest.current;
    setRead((was) => ({ status: 'loading', backlog: was.backlog }));
    try {
      const backlog = await loadBacklog(app.tasks, org, board, null);
      if (ticket === newest.current) setRead({ status: 'ready', backlog });
    } catch (failure) {
      if (ticket === newest.current) {
        setRead((was) => ({ status: 'error', code: sendErrorCode(failure), backlog: was.backlog }));
      }
    }
  }, [app, org, board]);
  useEffect(() => {
    const tickets = newest;
    void reload();
    return () => {
      // the reads of this visit write nothing more
      tickets.current += 1;
    };
  }, [reload]);
  return { read, reload };
}

/** The backlog of the open topic: one page per organization and topic. */
export function BacklogScreen() {
  const { org, topic } = useTopicView();
  return <TopicBacklog key={`${org} ${topic}`} />;
}

function TopicBacklog() {
  const { org, topic, name } = useTopicView();
  const { t } = useI18n();
  const [params] = useSearchParams();
  const boards = useTopicBoards(org, topic);
  const found = boards.read.status === 'ready' ? boards.read.boards.boards : [];
  const board = chosenBoard(boards.read, params.get('board'));
  const { profile } = useBoardProfile(org, board?.id ?? null);
  const boardName = useBoardName(board, profile);
  return (
    <Page
      head={
        <PageHead
          title={
            board === null
              ? t('backlog.title-loading', { topic: name })
              : t('backlog.title', { board: boardName, topic: name })
          }
          info={
            board === null || scrumBoard(board) ? undefined : (
              <Info topic={t('backlog.title', { board: boardName, topic: name })} testId="backlog.kanban.info">
                {t('backlog.kanban.info')}
              </Info>
            )
          }
          testId="backlog.head"
        />
      }
      testId="backlog"
      data={{ 'data-board': board?.id ?? '' }}
    >
      {board === null ? (
        <ReadState
          read={{
            answer: null,
            error: boards.read.status === 'error' ? boards.read.code : null,
            reload: boards.reload,
          }}
          failed="backlog.failed"
          loading="backlog.loading"
          testId="backlog.boards"
        />
      ) : (
        // a board of its own reads anew: its sprints, tasks and moves are its own
        <BacklogBody key={board.id} board={board} boards={found} />
      )}
    </Page>
  );
}

/** A dialog of the planning (module comment). */
type Dialog =
  { readonly kind: 'create' } | { readonly kind: 'start' | 'complete' | 'archive'; readonly sprint: Sprint };

/** How a dialog closes: with the words of its act, or null (cancelled); `stale` when it saw a refusal or a lost answer. */
type CloseDialog = (done: string | null, stale?: boolean) => void;

function BacklogBody({ board, boards }: { readonly board: Board; readonly boards: readonly Board[] }) {
  const { org, topic } = useTopicView();
  const { t } = useI18n();
  const [params] = useSearchParams();
  const scrum = scrumBoard(board);
  const names = useSprintNames(org);
  const planner = usePlanner(org) && scrum;
  const main = useBacklogRead(org, board.id);
  const backlog = main.read.backlog;
  const [dialog, setDialog] = useState<Dialog | null>(null);
  // the words of the newest act on a sprint, until the next one (a status the screen reader reads)
  const [done, setDone] = useState<string | null>(null);
  const read = {
    answer: backlog,
    error: main.read.status === 'error' ? main.read.code : null,
    reload: () => void main.reload(),
  };
  const sprints = backlog?.sprints ?? [];
  const active = sprints.find((item) => item.sprint.state === 'active') ?? null;
  const boardSearch = params.get('board');
  const boardLink =
    `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}/board` +
    (boardSearch === null || boardSearch === '' ? '' : `?board=${encodeURIComponent(boardSearch)}`);
  // a dialog closes with the words of its act, or without (cancelled); one that saw a refusal or a lost answer has the
  // backlog read again, so the sprint shows the state the hub holds now (another person or tab may have acted first)
  const closeWith: CloseDialog = (words, stale = false) => {
    setDialog(null);
    if (words !== null) setDone(words);
    if (words !== null || stale) void main.reload();
  };
  return (
    <div
      className="flex min-w-0 flex-col gap-3"
      data-testid="backlog.body"
      data-read={String(main.read.status === 'ready')}
    >
      <div className="flex min-w-0 flex-wrap items-end gap-4">
        {boards.length > 1 && <BoardChoice org={org} board={board} boards={boards} testId="backlog.board.choice" />}
        <Link
          className="inline-flex min-h-11 items-center px-1 text-sm text-theme-accent-text underline md:min-h-9"
          to={boardLink}
          data-testid="backlog.board"
        >
          {t('backlog.board')}
        </Link>
        {planner && backlog !== null && (
          <button
            type="button"
            className={`${PRIMARY} ml-auto`}
            aria-disabled={sprints.length >= SPRINTS_OPEN_MAX || undefined}
            aria-describedby={sprints.length >= SPRINTS_OPEN_MAX ? 'backlog-create-full' : undefined}
            onClick={() => {
              if (sprints.length < SPRINTS_OPEN_MAX) setDialog({ kind: 'create' });
            }}
            data-testid="backlog.create"
          >
            {t('backlog.create')}
          </button>
        )}
      </div>
      {planner && sprints.length >= SPRINTS_OPEN_MAX && (
        <p id="backlog-create-full" className="text-sm text-theme-text-muted" data-testid="backlog.create.full">
          {t('backlog.create.full', { max: String(SPRINTS_OPEN_MAX) })}
        </p>
      )}
      {planner && active !== null && sprints.some((item) => item.sprint.state === 'planned') && (
        <p id={START_ACTIVE} className="text-sm text-theme-text-muted" data-testid="backlog.start.active">
          {t('backlog.sprint.start.active')}
        </p>
      )}
      {!scrum && (
        <p className="text-sm text-theme-text-muted" data-testid="backlog.kanban">
          {t(board.computed ? 'backlog.kanban.computed' : 'backlog.kanban')}
        </p>
      )}
      <p className="text-sm text-theme-text" role="status" data-testid="backlog.done">
        {done}
      </p>
      {backlog === null ? (
        <ReadState read={read} failed="backlog.failed" loading="backlog.loading" testId="backlog.read" />
      ) : (
        <>
          <StaleFailure read={read} failed="backlog.failed" loading="backlog.loading" testId="backlog.stale" />
          <Planning
            board={board}
            backlog={backlog}
            names={names}
            planner={planner}
            hasActive={active !== null}
            onAct={setDialog}
            reload={main.reload}
          />
        </>
      )}
      {dialog?.kind === 'create' && <CreateDialog board={board} onClose={closeWith} />}
      {dialog?.kind === 'start' && (
        <StartDialog sprint={dialog.sprint} name={names.name(dialog.sprint)} onClose={closeWith} />
      )}
      {dialog?.kind === 'complete' && (
        <CompleteDialog
          sprint={dialog.sprint}
          name={names.name}
          planned={sprints.filter((item) => item.sprint.state === 'planned').map((item) => item.sprint)}
          onClose={closeWith}
        />
      )}
      {dialog?.kind === 'archive' && (
        <ArchiveDialog
          sprint={dialog.sprint}
          name={names.name(dialog.sprint)}
          count={sprints.find((item) => item.sprint.id === dialog.sprint.id)?.count ?? 0}
          onClose={closeWith}
        />
      )}
    </div>
  );
}

/** The sprints and the backlog proper with the shared drag and drop (module comment). */
function Planning({
  board,
  backlog,
  names,
  planner,
  hasActive,
  onAct,
  reload,
}: {
  readonly board: Board;
  readonly backlog: Backlog;
  readonly names: ReturnType<typeof useSprintNames>;
  readonly planner: boolean;
  readonly hasActive: boolean;
  readonly onAct: (dialog: Dialog) => void;
  readonly reload: () => Promise<void>;
}) {
  const { org } = useTopicView();
  const { app } = useAppEnv();
  const { t } = useI18n();
  const box = useRef<HTMLDivElement>(null);
  const scrum = scrumBoard(board);
  const parts = useMemo(
    () => [
      ...backlog.sprints.map((item) => ({ id: item.sprint.id, ids: item.ids })),
      { id: BACKLOG, ids: backlog.backlog.ids },
    ],
    [backlog],
  );
  // a board without sprints plans nothing: its tasks move only within their order
  const targets = useMemo(() => (scrum ? parts.map((part) => part.id) : []), [scrum, parts]);
  // the sprints this page showed: a refusal of a sprint the backlog read again no longer holds (completed or archived
  // meanwhile) still names it, never by its ID (state adjusted while rendering, as React does it for a changed prop)
  const [seen, setSeen] = useState(() => ({ backlog, sprints: sprintsSeen(new Map(), backlog) }));
  if (seen.backlog !== backlog) setSeen({ backlog, sprints: sprintsSeen(seen.sprints, backlog) });
  const words = (task: string): string => {
    const state = app.store.getState();
    const row = state.tasks.tasks[task];
    return row === undefined ? t('tasks.title.loading') : taskWords(state, row, t('tasks.title.loading'));
  };
  const targetName = (target: string): string => {
    if (isRankTarget(target)) {
      const place = rankOf(target);
      return 'before' in place
        ? t('board.rank.before', { task: words(place.before) })
        : t('board.rank.after', { task: words(place.after) });
    }
    if (target === BACKLOG) return t('backlog.part.backlog');
    const sprint = backlog.sprints.find((item) => item.sprint.id === target)?.sprint ?? seen.sprints.get(target);
    // a move kept from an earlier visit may name a sprint this visit never saw: its sealed name, else "Sprint"
    return sprint === undefined ? (names.named(target) ?? t('backlog.sprint.unknown')) : names.name(sprint);
  };
  // the sprints that stand open: the active one (else the first planned one) and every sprint a task was moved into,
  // so the task shows at its drop place; every other sprint stays closed until asked for (C6); a person's toggle wins
  const firstOpen =
    backlog.sprints.find((item) => item.sprint.state === 'active')?.sprint.id ?? backlog.sprints[0]?.sprint.id ?? null;
  const [toggled, setToggled] = useState<ReadonlyMap<string, boolean>>(() => new Map());
  const isOpen = (sprint: string): boolean => toggled.get(sprint) ?? sprint === firstOpen;
  const toggle = (sprint: string) =>
    setToggled((was) => new Map(was).set(sprint, !(was.get(sprint) ?? sprint === firstOpen)));
  // the further sprints show one at a time, the one chosen (else the first of them): a calm page with the hub's twenty
  const [further, setFurther] = useState<string | null>(null);
  const lead = backlog.sprints.slice(0, SPRINTS_LEAD);
  const rest = backlog.sprints.slice(SPRINTS_LEAD);
  const chosen = rest.find((item) => item.sprint.id === further) ?? rest[0] ?? null;
  const show = (sprint: string) => {
    if (rest.some((item) => item.sprint.id === sprint)) setFurther(sprint);
    setToggled((was) => new Map(was).set(sprint, true));
  };
  // whether the task of the newest planning follows its parent: the hub refuses a sprint alike for a sub-task that
  // follows its parent and for a sprint that no longer takes tasks, and the task tells them apart (`sprintRefusal`)
  const follows = useRef(false);
  const drag = useDragDrop({
    targets,
    itemName: words,
    targetName,
    place: `backlog ${org} ${board.id}`,
    onMove: async (task, to) => {
      // a sprint a task is moved into shows, open, with the task at its drop place
      if (!isRankTarget(to) && to !== BACKLOG) show(to);
      try {
        if (isRankTarget(to)) {
          await rankTask(app.tasks, task, rankOf(to));
        } else {
          const state = app.store.getState();
          const row = state.tasks.tasks[task];
          if (row === undefined) throw new HubError('not_found', 404);
          const own = ownTypeId(row);
          follows.current = followsParent(row, own === null ? null : selectOwnType(org, own)(state));
          await planTask(app.tasks, row, to === BACKLOG ? null : to);
        }
      } finally {
        // the backlog read again: the hub counts the sprints and the backlog anew, a closed sprint is gone from it
        await reload();
      }
    },
    refusal: {
      of: (error) => {
        const own = sprintRefusal(error, follows.current);
        return own === 'capacity' || own === 'parent' || own === 'closed'
          ? { reason: own, conditions: [] }
          : refusalOf(error);
      },
      // the shared drag and drop hands the IDs of the task and of its target: the texts name them, as the timeline does
      text: (reason, conditions, item, target) =>
        reason === 'capacity' || reason === 'parent' || reason === 'closed'
          ? t(`backlog.refused.${reason}`, { task: words(item), target: targetName(target) })
          : refusalText(t, reason, conditions, words(item), targetName(target)),
    },
    words: {
      pending: (item, to) => t('backlog.dnd.pending', { task: words(item), target: targetName(to) }),
      accepted: (item, to) => t('backlog.dnd.accepted', { task: words(item), target: targetName(to) }),
    },
    focusFallback: () => box.current,
  });
  // the part a task on its way to another part is shown in (its drop place), with the pending mark
  const moving =
    drag.state.phase === 'pending' && !isRankTarget(drag.state.to)
      ? { item: drag.state.item, to: drag.state.to }
      : null;
  const movedIds = (part: string, ids: readonly string[]): readonly string[] => {
    if (moving === null) return ids;
    if (moving.to === part) return ids.includes(moving.item) ? ids : [moving.item, ...ids];
    return ids.filter((id) => id !== moving.item);
  };
  // the tasks a sprint shows here: its first three (the task on its way first); "Show all" leads to the rest
  const sprintIds = (item: BacklogSprint): readonly string[] =>
    isOpen(item.sprint.id) ? movedIds(item.sprint.id, item.ids).slice(0, SPRINT_TASKS_SHOWN) : [];
  const shownSprints = chosen === null ? lead : [...lead, chosen];
  const step = drag.state;
  const standing = step.phase === 'refused' ? step.item : null;
  const shown =
    standing !== null &&
    (backlog.backlog.ids.includes(standing) || shownSprints.some((item) => sprintIds(item).includes(standing)));
  const sprintPart = (item: BacklogSprint) => (
    <SprintPart
      key={item.sprint.id}
      board={board}
      item={item}
      ids={sprintIds(item)}
      name={names.name(item.sprint)}
      goal={names.goal(item.sprint)}
      drag={drag}
      planner={planner}
      hasActive={hasActive}
      open={isOpen(item.sprint.id)}
      onToggle={() => toggle(item.sprint.id)}
      onAct={onAct}
    />
  );
  return (
    <div
      ref={box}
      tabIndex={-1}
      className="flex min-w-0 flex-col gap-3 focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
      data-testid="backlog.parts"
    >
      {/* a refusal of a task the backlog no longer shows stands above the parts, with its "Dismiss" */}
      {step.phase === 'refused' && !shown && <Refusal drag={drag} testId="backlog.refused" />}
      {lead.map(sprintPart)}
      {rest.length > 1 && chosen !== null && (
        <FurtherChoice
          sprints={rest.map((item) => item.sprint)}
          chosen={chosen.sprint.id}
          name={names.name}
          onChange={show}
        />
      )}
      {chosen !== null && sprintPart(chosen)}
      <Part
        board={board}
        part={BACKLOG}
        ids={movedIds(BACKLOG, backlog.backlog.ids)}
        count={backlog.backlog.count}
        more={backlog.backlog.more}
        drag={drag}
        heading={
          <span className="flex min-w-0 flex-wrap items-baseline gap-x-3">
            <span>{t(scrum ? 'backlog.part.backlog' : 'backlog.part.todo')}</span>
            <PartFigures
              board={board}
              count={backlog.backlog.count}
              estimate={backlog.backlog.estimate}
              more={backlog.backlog.more}
            />
          </span>
        }
      />
      <Announcer drag={drag} testId="backlog.live" />
    </div>
  );
}

/** The hub's count and estimate of a part, in the board's unit ("more than" over the first 1000 tasks). */
function PartFigures({
  board,
  count,
  estimate,
  more,
}: {
  readonly board: Board;
  readonly count: number;
  readonly estimate: number;
  readonly more: boolean;
}) {
  const { t, locale } = useI18n();
  const tasks = taskCount(t, locale, count);
  const text =
    board.estimateUnit === 'tasks'
      ? tasks
      : t('backlog.figures', { tasks, estimate: unitFigure(t, locale, board.estimateUnit, estimate) });
  return (
    <span className="text-sm font-normal tabular-nums text-theme-text-muted" data-testid="backlog.part.figures">
      {more ? t('backlog.figures.more', { figures: text }) : text}
    </span>
  );
}

/** The choice of the further sprint the backlog shows (after the first one): the board's further open sprints by name
 *  and state, as the board's own choice of a sprint (`SprintChoice` of `parts.tsx`). */
function FurtherChoice({
  sprints,
  chosen,
  name,
  onChange,
}: {
  readonly sprints: readonly Sprint[];
  readonly chosen: string;
  readonly name: (sprint: Pick<Sprint, 'id' | 'number'>) => string;
  readonly onChange: (sprint: string) => void;
}) {
  const { t, locale } = useI18n();
  const id = useId();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-1" data-testid="backlog.further">
      <label htmlFor={id} className="text-sm font-medium text-theme-text">
        {t('backlog.further', { count: formatNumber(sprints.length, locale) })}
      </label>
      <select
        id={id}
        className="min-h-11 min-w-0 max-w-full rounded border border-theme-border bg-theme-surface px-2 text-sm text-theme-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
        value={chosen}
        onChange={(event) => onChange(event.target.value)}
        data-testid="backlog.further.choice"
      >
        {sprints.map((sprint) => (
          <option key={sprint.id} value={sprint.id}>
            {`${name(sprint)} (${t(`backlog.state.${sprint.state}`)})`}
          </option>
        ))}
      </select>
    </div>
  );
}

/** A sprint: its head (name, state, days, figures, goal and the planner's acts), closed or open with its tasks. */
function SprintPart({
  board,
  item,
  ids,
  name,
  goal,
  drag,
  planner,
  hasActive,
  open,
  onToggle,
  onAct,
}: {
  readonly board: Board;
  readonly item: BacklogSprint;
  readonly ids: readonly string[];
  readonly name: string;
  readonly goal: string | null;
  readonly drag: DragDrop;
  readonly planner: boolean;
  readonly hasActive: boolean;
  /** Whether its tasks show; a closed sprint is still a drop target, with its head alone. */
  readonly open: boolean;
  readonly onToggle: () => void;
  readonly onAct: (dialog: Dialog) => void;
}) {
  const { t, locale } = useI18n();
  const { sprint } = item;
  // the days by the language, as the dates section and the timeline show them (06-web.md §12.3c)
  const days =
    sprint.start === null || sprint.end === null
      ? t('backlog.days.none')
      : t('backlog.days', { start: formatDay(sprint.start, locale), end: formatDay(sprint.end, locale) });
  // an act that is off says why in the button's title and in the page's sentence it names (`START_ACTIVE`)
  const act = (kind: 'start' | 'complete' | 'archive', disabled: string | null = null, why?: string) => (
    <button
      type="button"
      className={DIALOG_BUTTON}
      aria-disabled={disabled !== null || drag.state.phase === 'pending' || undefined}
      aria-describedby={disabled === null ? undefined : why}
      title={disabled ?? undefined}
      onClick={() => {
        if (disabled === null && drag.state.phase !== 'pending') onAct({ kind, sprint });
      }}
      data-testid={`backlog.sprint.${kind}`}
    >
      {t(`backlog.sprint.${kind}`)}
    </button>
  );
  return (
    <Part
      board={board}
      part={sprint.id}
      ids={open ? ids : []}
      closed={!open}
      count={item.count}
      more={false}
      drag={drag}
      sprint={sprint}
      heading={
        <span className="flex min-w-0 flex-col gap-1">
          <span className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
            <button
              type="button"
              className="inline-flex min-h-11 min-w-0 items-center gap-2 rounded px-1 text-left font-semibold text-theme-text hover:bg-theme-surface focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus md:min-h-9"
              aria-expanded={open}
              onClick={onToggle}
              data-testid="backlog.sprint.toggle"
            >
              <span className="[overflow-wrap:anywhere]" data-testid="backlog.sprint.name">
                {name}
              </span>
            </button>
            <span className="text-sm font-normal text-theme-text-muted" data-testid="backlog.sprint.state">
              {t(`backlog.state.${sprint.state}`)}
            </span>
            <span className="text-sm font-normal text-theme-text-muted" data-testid="backlog.sprint.days">
              {days}
            </span>
            <PartFigures board={board} count={item.count} estimate={item.estimate} more={false} />
            {goal !== null && (
              <span
                className="min-w-0 text-sm font-normal text-theme-text-muted [overflow-wrap:anywhere]"
                data-testid="backlog.sprint.goal"
              >
                {t('backlog.health.goal', { goal })}
              </span>
            )}
            {planner && (
              <span className="ml-auto flex min-w-0 flex-wrap items-center gap-2" data-testid="backlog.sprint.acts">
                {sprint.state === 'planned' &&
                  act('start', hasActive ? t('backlog.sprint.start.active') : null, START_ACTIVE)}
                {sprint.state === 'active' && act('complete')}
                {sprint.state === 'planned' && act('archive')}
              </span>
            )}
          </span>
        </span>
      }
    />
  );
}

/** One part (a sprint or the backlog proper): its head, its first tasks and "Show all"; a drop target of the
 *  planning. */
function Part({
  board,
  part,
  ids,
  count,
  more,
  drag,
  heading,
  sprint = null,
  closed = false,
}: {
  readonly board: Board;
  readonly part: string;
  readonly ids: readonly string[];
  readonly count: number;
  readonly more: boolean;
  readonly drag: DragDrop;
  readonly heading: ReactNode;
  readonly sprint?: Sprint | null;
  readonly closed?: boolean;
}) {
  const { org, topic } = useTopicView();
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [params] = useSearchParams();
  const headingId = useId();
  const rows = useStore(
    useMemo(() => selectRowsOf(ids), [ids]),
    app.store,
  );
  useTitles(rows);
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const person = useCallback((id: string) => personName(t, directory, id), [t, directory]);
  const lifted = drag.state.phase === 'lifted';
  return (
    <section
      className={`flex min-w-0 flex-col gap-2 rounded border border-theme-border bg-theme-surface-sunken p-2 ${DROP_OVER}`}
      aria-labelledby={headingId}
      data-testid="backlog.part"
      data-part={part}
      data-state={sprint?.state ?? 'backlog'}
      {...(drag.options.targets.includes(part) ? dropZone(drag, part) : {})}
    >
      {/* "Show all" shares the heading's line where the page is wide enough (C2) */}
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
        <h2 id={headingId} className="min-w-0 flex-1 basis-64 px-1 text-sm font-semibold text-theme-text">
          {heading}
        </h2>
        {!closed && (count > ids.length || more) && (
          <Link
            className="inline-flex min-h-11 items-center px-1 text-sm text-theme-accent-text underline md:min-h-9"
            to={partPath(org, topic, sprint?.id ?? null, params)}
            data-testid="backlog.part.all"
          >
            {t(more ? 'backlog.part.all.more' : 'backlog.part.all', { count: formatNumber(count, locale) })}
          </Link>
        )}
      </div>
      {!closed &&
        (rows.length === 0 ? (
          <p
            className="rounded border border-dashed border-theme-border px-2 py-4 text-sm text-theme-text-muted"
            data-testid="backlog.part.empty"
          >
            {lifted && drag.options.targets.includes(part)
              ? t('work.dnd.target', { target: drag.options.targetName(part) })
              : t(sprint === null ? 'backlog.part.backlog.empty' : 'backlog.part.sprint.empty')}
          </p>
        ) : (
          <ol className="flex min-w-0 flex-col gap-1" data-testid="backlog.tasks">
            {rows.map((row, at) => (
              <Item
                key={row.task_id}
                board={board}
                row={row}
                part={part}
                drag={drag}
                above={at > 0 ? rows[at - 1]!.task_id : null}
                below={at < rows.length - 1 ? rows[at + 1]!.task_id : null}
                moreBelow={at === rows.length - 1 && (count > ids.length || more)}
                person={row.assignee_id == null ? null : person(row.assignee_id)}
              />
            ))}
          </ol>
        ))}
    </section>
  );
}

/** The face of a task's "Move to …" menu: three dots, as on the board. */
const MOVE_FACE = (
  <span className="flex w-7 justify-center md:w-4">
    <svg
      viewBox="0 0 16 16"
      className="h-4 w-4 fill-current text-theme-text-muted"
      aria-hidden="true"
      focusable="false"
    >
      <circle cx="3" cy="8" r="1.5" />
      <circle cx="8" cy="8" r="1.5" />
      <circle cx="13" cy="8" r="1.5" />
    </svg>
  </span>
);

/** A task of a part: its ticket parts and points, and for a writer the handle, the arrows and "Move to …". */
function Item({
  board,
  row,
  part,
  drag,
  above,
  below,
  moreBelow,
  person,
}: {
  readonly board: Board;
  readonly row: TaskRow;
  readonly part: string;
  readonly drag: DragDrop;
  readonly above: string | null;
  readonly below: string | null;
  /** The last task shown of a part with more tasks: the hub places a task only beside one the request names, so "Move
   *  down" stays off and says why (as on the board). */
  readonly moreBelow: boolean;
  readonly person: string | null;
}) {
  const { t, locale } = useI18n();
  const title = useTitle(row);
  const { state, userId } = useOrgView(row.org_id);
  const writer = state !== null && userId !== null && state.canWriteWg(userId, row.wg_id);
  const scrum = scrumBoard(board);
  const task = row.task_id;
  const pending = isPending(drag.state, task);
  const busy = drag.state.phase === 'pending';
  const lifted = drag.state.phase === 'lifted' && drag.state.item === task;
  const words = drag.options.itemName(task);
  const points = pointsOf(row);
  const hiddenBelow = (step: 'up' | 'down', anchor: string | null) => step === 'down' && anchor === null && moreBelow;
  const arrow = (step: 'up' | 'down', anchor: string | null) => (
    <button
      ref={drag.control(step, task)}
      type="button"
      className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-theme-text-muted md:w-9 hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:opacity-40"
      aria-label={t(hiddenBelow(step, anchor) ? 'backlog.task.down.hidden' : `board.card.${step}`, { task: words })}
      title={hiddenBelow(step, anchor) ? t('backlog.task.down.hidden', { task: words }) : undefined}
      aria-disabled={anchor === null || busy || undefined}
      onClick={() => {
        if (anchor === null || busy) return;
        drag.move(task, part, rankTarget(step === 'up' ? 'before' : 'after', anchor), step);
      }}
      data-testid={`backlog.task.${step}`}
    >
      <svg viewBox="0 0 16 16" className="h-4 w-4" aria-hidden="true" focusable="false">
        <path
          d={step === 'up' ? 'M4 10l4-4 4 4' : 'M4 6l4 4 4-4'}
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      </svg>
    </button>
  );
  return (
    <li
      className={`flex min-w-0 flex-col gap-1 rounded border border-theme-border bg-theme-surface px-2 py-0.5 ${lifted ? 'outline outline-2 outline-theme-accent-border-strong' : ''}`}
      data-testid="backlog.task"
      data-task={task}
      data-pending={pending}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-1">
        {writer && scrum && <DragHandle drag={drag} item={task} from={part} testId="backlog.task.handle" />}
        <Link
          className="flex min-h-11 min-w-0 flex-1 basis-24 items-center text-sm text-theme-accent-text underline [overflow-wrap:anywhere] md:min-h-9"
          to={`/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(task)}`}
          data-testid="backlog.task.link"
        >
          <span className="min-w-0">
            <TaskKey row={row} />
            {title.status === 'verified' ? title.text : t('tasks.title.loading')}
          </span>
        </Link>
        {/* the ticket parts, points and controls in the link's line where it is wide enough, else together in one line
            below it, so ten tasks keep the page calm (C2) */}
        <div className="flex min-w-0 flex-1 basis-full flex-wrap items-center gap-x-2 gap-y-1 md:flex-none md:basis-auto">
          <span className="flex min-h-11 min-w-0 flex-1 basis-32 flex-wrap items-center gap-x-2 gap-y-1 md:min-h-9 md:flex-none">
            <TicketParts row={row} person={person} testId="backlog.task.ticket" />
            {points !== null && (
              <span className="text-xs tabular-nums text-theme-text-muted" data-testid="backlog.task.points">
                {unitFigure(t, locale, 'points', points)}
              </span>
            )}
          </span>
          {(writer || pending) && (
            <div className="ml-auto flex shrink-0 items-center gap-1" data-testid="backlog.task.controls">
              {writer && (
                <>
                  {arrow('up', above)}
                  {arrow('down', below)}
                  {scrum && (
                    <MoveMenu
                      drag={drag}
                      item={task}
                      from={part}
                      face={MOVE_FACE}
                      align="end"
                      testId="backlog.task.menu"
                    />
                  )}
                </>
              )}
              {pending && <PendingMark testId="backlog.task.pending" />}
            </div>
          )}
        </div>
      </div>
      {drag.state.phase === 'refused' && drag.state.item === task && (
        <Refusal drag={drag} testId="backlog.task.refused" />
      )}
    </li>
  );
}

// --- the dialogs of the planning ---

/** The failure of an act on a sprint in words: the hub's refusals of the acts the page knows (a full sprint, an active
 *  one, a sprint that changed meanwhile), else the reason of the answer. */
function useActFailure(): (error: unknown) => string {
  const { t } = useI18n();
  const reason = useReason();
  return (error) => {
    const own = sprintRefusal(error);
    return own === 'capacity' || own === 'active' || own === 'state' || own === 'archived'
      ? t(`backlog.act.${own}`)
      : t('backlog.act.failed', { reason: reason(sendErrorCode(error)) });
  };
}

/** A field of a dialog: its label, its control with the (i) that explains it (`info`), and what is wrong with it. */
function Field({
  id,
  label,
  info,
  problem,
  children,
}: {
  readonly id: string;
  readonly label: string;
  readonly info?: ReactNode;
  readonly problem?: string | null | undefined;
  readonly children: ReactNode;
}) {
  const control = (
    <div className="flex min-w-0 flex-col gap-1">
      <label htmlFor={id} className="text-sm font-medium text-theme-text">
        {label}
      </label>
      {children}
    </div>
  );
  return (
    <div className="flex min-w-0 flex-col gap-1">
      {info === undefined ? control : <InfoField info={info}>{control}</InfoField>}
      {problem != null && (
        <p id={`${id}-problem`} className="text-xs text-theme-danger-text" data-testid="backlog.dialog.problem">
          {problem}
        </p>
      )}
    </div>
  );
}

function DialogShell({
  title,
  testId,
  busy,
  failure,
  primary,
  onCancel,
  onSubmit,
  children,
}: {
  readonly title: string;
  readonly testId: string;
  readonly busy: boolean;
  readonly failure: string | null;
  readonly primary: string;
  readonly onCancel: () => void;
  readonly onSubmit: () => void;
  readonly children?: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <Sheet title={title} testId={testId} busy={busy} onClose={onCancel}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) onSubmit();
        }}
        data-testid={`${testId}.form`}
      >
        {children}
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid={`${testId}.saving`}>
            {t('backlog.dialog.saving')}
          </p>
        )}
        {failure !== null && (
          <p className="text-sm text-theme-danger-text" role="alert" data-testid={`${testId}.failed`}>
            {failure}
          </p>
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={onCancel}
            data-testid={`${testId}.cancel`}
          >
            {t('backlog.dialog.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid={`${testId}.save`}>
            {primary}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** "Create sprint": a planned sprint under an ID chosen once (a save repeated after a lost answer is the same sprint),
 *  then its sealed name and goal where one is given. */
function CreateDialog({ board, onClose }: { readonly board: Board; readonly onClose: CloseDialog }) {
  const { org } = useTopicView();
  const { app } = useAppEnv();
  const { t } = useI18n();
  const failureOf = useActFailure();
  const [id] = useState(() => uuid7(app.tasks.now()));
  const [name, setName] = useState('');
  const [goal, setGoal] = useState('');
  const [problem, setProblem] = useState<'name' | 'goal' | 'goal-name' | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [stored, setStored] = useState<Sprint | null>(null);
  const save = async () => {
    const typed = name.trim() === '' ? '' : checkedSprintName(name);
    const aim = checkedGoal(goal);
    if (typed === null) return setProblem('name');
    if (aim === null) return setProblem('goal');
    if (typed === '' && aim !== '') return setProblem('goal-name');
    setProblem(null);
    setBusy(true);
    setFailure(null);
    let sprint = stored;
    try {
      if (sprint === null) {
        sprint = await createSprint(app.tasks, org, board.id, id);
        setStored(sprint);
      }
      if (typed !== '') await writeSprintProfile(app.tasks, org, id, typed, aim);
      onClose(
        t('backlog.done.created', {
          sprint: typed === '' ? t('backlog.sprint.numbered', { number: String(sprint.number) }) : typed,
        }),
      );
    } catch (error) {
      // the sprint stands once the hub stored it: a failed name says so, and "Create" writes only the name again
      setFailure(sprint === null ? failureOf(error) : t('backlog.create.name-failed'));
      setBusy(false);
    }
  };
  const problems: Record<string, string> = {
    name: t('backlog.create.name.invalid', { max: String(SPRINT_NAME_MAX) }),
    goal: t('backlog.create.goal.invalid', { max: String(SPRINT_GOAL_MAX) }),
    'goal-name': t('backlog.create.goal.needs-name'),
  };
  return (
    <DialogShell
      title={t('backlog.create.title')}
      testId="backlog.create.dialog"
      busy={busy}
      failure={failure}
      primary={t('backlog.create')}
      onCancel={() => onClose(stored === null ? null : t('backlog.done.created-unnamed'), failure !== null)}
      onSubmit={() => void save()}
    >
      <Field
        id={`${id}-name`}
        label={t('backlog.create.name')}
        info={
          <Info topic={t('backlog.create.name')} testId="backlog.create.name.info">
            {t('backlog.create.name.hint')}
          </Info>
        }
        problem={problem === 'name' || problem === 'goal-name' ? problems[problem] : null}
      >
        <input
          id={`${id}-name`}
          className={INPUT}
          value={name}
          maxLength={SPRINT_NAME_MAX * 2}
          disabled={busy}
          aria-invalid={problem === 'name' || problem === 'goal-name' ? true : undefined}
          onChange={(event) => setName(event.target.value)}
          data-testid="backlog.create.name"
        />
      </Field>
      <Field id={`${id}-goal`} label={t('backlog.create.goal')} problem={problem === 'goal' ? problems.goal : null}>
        <textarea
          id={`${id}-goal`}
          className={`${INPUT} py-2`}
          rows={3}
          value={goal}
          disabled={busy}
          aria-invalid={problem === 'goal' ? true : undefined}
          onChange={(event) => setGoal(event.target.value)}
          data-testid="backlog.create.goal"
        />
      </Field>
    </DialogShell>
  );
}

/** The day `days` after `day` (UTC days `YYYY-MM-DD`). */
const dayAfter = (day: string, days: number): string =>
  new Date(Date.parse(`${day}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);

/** "Start sprint": its first and last day (two weeks from today, as proposed). The days are UTC days, as the hub keeps
 *  them, so "today" is the UTC day, and the (i) of the first day says so. */
function StartDialog({
  sprint,
  name,
  onClose,
}: {
  readonly sprint: Sprint;
  readonly name: string;
  readonly onClose: CloseDialog;
}) {
  const { org } = useTopicView();
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const failureOf = useActFailure();
  const id = useId();
  // the UTC day the fields take; the explanation shows it by the language
  const today = new Date(app.tasks.now()).toISOString().slice(0, 10);
  const [start, setStart] = useState(sprint.start ?? today);
  const [end, setEnd] = useState(sprint.end ?? dayAfter(sprint.start ?? today, 13));
  const [problem, setProblem] = useState<ReturnType<typeof sprintDaysProblem>>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const save = async () => {
    const found = sprintDaysProblem(start, end);
    setProblem(found);
    if (found !== null) return;
    setBusy(true);
    setFailure(null);
    try {
      await startSprint(app.tasks, org, sprint.id, start, end);
      onClose(t('backlog.done.started', { sprint: name }));
    } catch (error) {
      setFailure(failureOf(error));
      setBusy(false);
    }
  };
  return (
    <DialogShell
      title={t('backlog.start.title', { sprint: name })}
      testId="backlog.start.dialog"
      busy={busy}
      failure={failure}
      primary={t('backlog.sprint.start')}
      onCancel={() => onClose(null, failure !== null)}
      onSubmit={() => void save()}
    >
      <Field
        id={`${id}-start`}
        label={t('backlog.start.first')}
        info={
          <Info topic={t('backlog.start.first')} testId="backlog.start.utc">
            {t('backlog.start.first.info', { today: formatDay(today, locale) })}
          </Info>
        }
      >
        <input
          id={`${id}-start`}
          type="date"
          className={INPUT}
          value={start}
          disabled={busy}
          onChange={(event) => setStart(event.target.value)}
          data-testid="backlog.start.first"
        />
      </Field>
      <Field
        id={`${id}-end`}
        label={t('backlog.start.last')}
        problem={problem === null ? null : t(`backlog.start.${problem}`)}
      >
        <input
          id={`${id}-end`}
          type="date"
          className={INPUT}
          value={end}
          disabled={busy}
          aria-invalid={problem !== null ? true : undefined}
          onChange={(event) => setEnd(event.target.value)}
          data-testid="backlog.start.last"
        />
      </Field>
    </DialogShell>
  );
}

/** "Complete sprint": its open tasks go to a planned sprint or to the backlog; the page then says how many the hub
 *  moved (over the tasks the reader reads). */
function CompleteDialog({
  sprint,
  name,
  planned,
  onClose,
}: {
  readonly sprint: Sprint;
  readonly name: (sprint: Pick<Sprint, 'id' | 'number'>) => string;
  readonly planned: readonly Sprint[];
  readonly onClose: CloseDialog;
}) {
  const { org } = useTopicView();
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const failureOf = useActFailure();
  const id = useId();
  const [to, setTo] = useState<string>(BACKLOG);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const save = async () => {
    setBusy(true);
    setFailure(null);
    try {
      const target = to === BACKLOG ? null : to;
      const done = await completeSprint(app.tasks, org, sprint.id, target);
      const into = planned.find((item) => item.id === target);
      onClose(
        t(into === undefined ? 'backlog.done.completed' : 'backlog.done.completed-to', {
          sprint: name(sprint),
          target: into === undefined ? '' : name(into),
          moved: taskCount(t, locale, done.moved),
          backlog: taskCount(t, locale, done.toBacklog),
        }),
      );
    } catch (error) {
      setFailure(failureOf(error));
      setBusy(false);
    }
  };
  return (
    <DialogShell
      title={t('backlog.complete.title', { sprint: name(sprint) })}
      testId="backlog.complete.dialog"
      busy={busy}
      failure={failure}
      primary={t('backlog.sprint.complete')}
      onCancel={() => onClose(null, failure !== null)}
      onSubmit={() => void save()}
    >
      <p className="text-sm text-theme-text-body">{t('backlog.complete.intro')}</p>
      <Field id={`${id}-to`} label={t('backlog.complete.to')}>
        <select
          id={`${id}-to`}
          className={INPUT}
          value={to}
          disabled={busy}
          onChange={(event) => setTo(event.target.value)}
          data-testid="backlog.complete.to"
        >
          <option value={BACKLOG}>{t('backlog.part.backlog')}</option>
          {planned.map((item) => (
            <option key={item.id} value={item.id}>
              {name(item)}
            </option>
          ))}
        </select>
      </Field>
    </DialogShell>
  );
}

/** "Archive" of a planned sprint: its tasks go to the backlog; the sprint stays, archived (E-66). The hub answers a
 *  repetition - after a lost answer, or when another person archived it first - unchanged, with no task moved: the
 *  page then says that the sprint is archived and its tasks are in the backlog, without a count it no longer knows. */
function ArchiveDialog({
  sprint,
  name,
  count,
  onClose,
}: {
  readonly sprint: Sprint;
  readonly name: string;
  /** The hub's count of the sprint's tasks as the backlog showed it. */
  readonly count: number;
  readonly onClose: CloseDialog;
}) {
  const { org } = useTopicView();
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const failureOf = useActFailure();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  // an earlier send of this dialog whose answer was lost: the hub may have archived the sprint already
  const [doubt, setDoubt] = useState(false);
  const save = async () => {
    setBusy(true);
    setFailure(null);
    try {
      const done = await archiveSprint(app.tasks, org, sprint.id);
      const repeated = done.toBacklog === 0 && (doubt || count > 0);
      onClose(
        repeated
          ? t('backlog.done.archived-already', { sprint: name })
          : t('backlog.done.archived', { sprint: name, backlog: taskCount(t, locale, done.toBacklog) }),
      );
    } catch (error) {
      // every failure without a refusal of the hub (a 4xx) may have arrived: a lost answer is `HubError('unavailable', 0)`
      if (!(error instanceof HubError && error.status >= 400 && error.status < 500)) setDoubt(true);
      setFailure(failureOf(error));
      setBusy(false);
    }
  };
  return (
    <DialogShell
      title={t('backlog.archive.title', { sprint: name })}
      testId="backlog.archive.dialog"
      busy={busy}
      failure={failure}
      primary={t('backlog.sprint.archive')}
      onCancel={() => onClose(null, failure !== null)}
      onSubmit={() => void save()}
    >
      <p className="text-sm text-theme-text-body">{t('backlog.archive.intro')}</p>
    </DialogShell>
  );
}
