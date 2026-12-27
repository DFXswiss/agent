// The status button of the task page (ADR-906 sections 1 and 10, "the status button with the transitions the hub
// answers"; work package WM-08). It shows the task's status as its lozenge - the own status by its name, the category
// for a default status and for a reader without the organization key (invariant 16) - and, for a writer, opens the
// moves the hub answers (`core/work/transitions.ts`): each move by its transition's name, else by its target status;
// a move whose conditions still fail stands in the menu with what it needs and cannot be chosen; a move that needs a
// resolution asks for one first (the organization's live resolutions, by their sealed names). No client judges a
// transition: the menu offers what the hub answered and nothing else.
//
// The moves are the shared drag and drop of work management (`ui/work/DragDrop.tsx`): the button is its "Move to …"
// (`MoveMenu`, with the lozenge as its face) and a move is its menu's move (`useDragDrop`) - pending until the hub
// answers (the lozenge keeps the status the hub holds, the pending mark beside it, the button stays focusable and opens
// nothing), the hub's refusal in words beside the button with "Dismiss" (`Refusal`), its focus rule (the button keeps
// the focus through every step) and its live region, which says each event once (`Announcer`). The resolution is the
// step the place asks before such a move (`asks`).
import { type ReactNode, type RefObject, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { sendErrorCode } from '../../../../core/tasks/send';
import { orgSealed, loadResolutionNames, selectMoveNames, type WorkNames } from '../../../../core/work/names';
import { statusLabel, type WorkRow } from '../../../../core/work/naming';
import { loadResolutions } from '../../../../core/work/resolutions';
import {
  loadDefaults,
  loadMoves,
  type Move,
  type Moves,
  moveTask,
  needsResolution,
  otherBlocks,
  pageRefusal,
  type PageRefusal,
} from '../../../../core/work/transitions';
import { OVERVIEW_LIMIT } from '../../../calm/Overview';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { Picker } from '../../../lists/Picker';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { Announcer, type MenuNotice, MoveMenu, PendingMark, Refusal, useDragDrop } from '../../../work/DragDrop';
import { useWorkNames } from '../../../work/hooks';
import { Lozenge } from '../../../work/Lozenge';
import { focusBack, refusedText, useTaskWords } from './parts';
import '../../../../core/i18n/lazy/tickets';
import '../../../../core/i18n/lazy/work';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly moves: Moves };

const noNames = () => null;

const NO_DEFAULTS: ReadonlySet<string> = new Set();

const NO_MOVES: readonly Move[] = [];

/**
 * A move as a target of the drag and drop: the move itself, written out - so a target names its move also after the
 * moves were read again (the words of a refusal, the step of a resolution).
 */
const targetOf = (move: Move): string => JSON.stringify(move);
const moveOf = (target: string): Move => JSON.parse(target) as Move;

/** Where the task stands: the item's place, never a target (the hub's answer names no move to it). */
const HERE = '';

/**
 * The name of a move's target: the transition's name, else the status it leads to as the lozenge will show it - a
 * default status (`defaults`) by its category, as every place shows a task in it (module comment).
 */
function useTargetName(
  row: WorkRow,
  names: WorkNames | null,
  defaults: ReadonlySet<string>,
): { readonly target: (move: Move) => string; readonly status: (move: Move) => string } {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const moveNames = useStore(names === null ? noNames : selectMoveNames(row.org_id), app.store);
  // the status a move leads to, as the lozenge shows a task in it: what a pending move and its acceptance announce
  const status = useCallback(
    (move: Move) => {
      const to = move.to !== null && defaults.has(move.to) ? null : move.to;
      const label = statusLabel({ ...row, status: move.category, status_id: to }, names);
      return label.name ?? t(`tickets.status.${label.category}`);
    },
    [names, row, t, defaults],
  );
  const target = useCallback(
    (move: Move) => {
      const named = move.transition === null ? undefined : moveNames?.transitions.get(move.transition);
      return named ?? status(move);
    },
    [moveNames, status],
  );
  return useMemo(() => ({ target, status }), [target, status]);
}

/** The version of a task the moves depend on: they are read again when it changes. */
const versionOf = (row: WorkRow): string =>
  [row.state, row.status, row.status_id, row.assignee_id, row.topic_id, row.resolution_id].join('|');

/** One resolution to choose. */
interface ResolutionChoice {
  readonly id: string;
  readonly name: string;
  /** The name of the group of radio buttons. */
  readonly group: string;
  readonly checked: boolean;
  readonly onChoose: (id: string) => void;
  /** The first one: it takes the focus once the resolutions are read. */
  readonly first: RefObject<HTMLInputElement> | undefined;
}

function ResolutionRow({ item }: RowProps<ResolutionChoice>) {
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm text-theme-text">
      <input
        ref={item.first}
        type="radio"
        name={item.group}
        value={item.id}
        checked={item.checked}
        onChange={() => item.onChoose(item.id)}
        data-testid="task.status.resolution.option"
      />
      {item.name}
    </label>
  );
}

/** The resolutions of the organization, asked for before a move that needs one (module comment). */
function ResolutionStep({
  row,
  target,
  onMove,
  onCancel,
}: {
  readonly row: WorkRow;
  readonly target: string;
  readonly onMove: (resolution: string) => void;
  readonly onCancel: () => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const [read, setRead] = useState<
    { status: 'loading' } | { status: 'error'; code: string } | { status: 'ready'; ids: string[] }
  >({ status: 'loading' });
  const [round, setRound] = useState(0);
  const [chosen, setChosen] = useState<string | null>(null);
  const names = useStore(selectMoveNames(row.org_id), app.store);
  const sealed = useStore(orgSealed(row.org_id), app.store);
  const first = useRef<HTMLInputElement>(null);
  const form = useRef<HTMLFormElement>(null);
  const group = useRef<HTMLFieldSetElement>(null);
  const retry = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    let live = true;
    if (sealed) void loadResolutionNames(app.tasks, row.org_id).catch(() => 0);
    loadResolutions(app.tasks, row.org_id).then(
      (ids) => live && setRead({ status: 'ready', ids }),
      (failure: unknown) => live && setRead({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, row.org_id, sealed, round]);
  // the step takes the focus when it opens (its group, named by its legend), so Escape cancels at once and the focus
  // never falls to the body while the resolutions are read
  useEffect(() => group.current?.focus(), []);
  // once read: the first resolution, or "Read the resolutions again" after a failure - only while the focus is still in
  // the step (or lost to the body), never taken from where the person moved it
  const status = read.status;
  useEffect(() => {
    const target = status === 'ready' ? first.current : status === 'error' ? retry.current : null;
    focusBack(target, form.current);
  }, [status]);
  return (
    <form
      ref={form}
      className="flex w-full flex-col gap-2 rounded border border-theme-border bg-theme-surface p-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (chosen !== null) onMove(chosen);
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        onCancel();
      }}
      data-testid="task.status.resolution"
    >
      <fieldset
        ref={group}
        tabIndex={-1}
        className="flex min-w-0 flex-col gap-1 focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
        aria-busy={read.status === 'loading'}
        data-testid="task.status.resolution.group"
      >
        <legend className="text-sm font-medium text-theme-text">{t('work.page.resolution.legend', { target })}</legend>
        {read.status === 'loading' && (
          <p className="text-sm text-theme-text-muted" data-testid="task.status.resolution.loading">
            {t('work.page.resolution.loading')}
          </p>
        )}
        {read.status === 'error' && (
          <p className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" data-code={read.code}>
            {t('work.page.resolution.failed', { reason: error(read.code).title })}
            <button
              ref={retry}
              type="button"
              className="min-h-11 rounded border border-theme-border px-4"
              onClick={() => {
                // the button goes while the resolutions are read again: the focus waits on the step's group
                group.current?.focus();
                setRead({ status: 'loading' });
                setRound((value) => value + 1);
              }}
              data-testid="task.status.resolution.retry"
            >
              {t('work.page.resolution.retry')}
            </button>
          </p>
        )}
        {/* no live resolution: the hub accepts none for this move, so the step says why it cannot go on */}
        {read.status === 'ready' && read.ids.length === 0 && (
          <p className="text-sm text-theme-text-muted" role="status" data-testid="task.status.resolution.none">
            {t('work.page.resolution.none')}
          </p>
        )}
        {/* more than ten: the first ten and a search */}
        {read.status === 'ready' && read.ids.length > 0 && (
          <Picker<ResolutionChoice>
            items={read.ids.map((resolution, index) => ({
              id: resolution,
              // a resolution whose name the reader cannot open has a neutral label (invariant 16)
              name: names.resolutions.get(resolution) ?? t('work.page.resolution.unnamed', { number: index + 1 }),
              group: `${id}-resolution`,
              checked: chosen === resolution,
              onChoose: setChosen,
              first: index === 0 ? first : undefined,
            }))}
            getKey={(item) => item.id}
            text={(item) => item.name}
            Row={ResolutionRow}
            testId="task.status.resolution.picker"
            label={t('work.page.resolution.legend', { target })}
            limit={OVERVIEW_LIMIT}
          />
        )}
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          className="min-h-11 rounded bg-blue-700 px-4 text-sm text-white disabled:opacity-50"
          disabled={chosen === null}
          data-testid="task.status.resolution.move"
        >
          {t('work.page.resolution.move', { target })}
        </button>
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-4 text-sm"
          onClick={onCancel}
          data-testid="task.status.resolution.cancel"
        >
          {t('work.page.resolution.cancel')}
        </button>
      </div>
    </form>
  );
}

/**
 * The status of `row` (module comment): a button with the hub's moves for a writer, the lozenge alone for a reader.
 * `beside`: the agent's state, shown beside the status (ADR-906 section 10).
 */
export function StatusButton({
  row,
  writer,
  beside,
  testId = 'task.status',
}: {
  readonly row: WorkRow;
  readonly writer: boolean;
  readonly beside?: ReactNode;
  readonly testId?: string;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const names = useWorkNames(row.org_id);
  const label = statusLabel(row, names);
  const shown = label.name ?? t(`tickets.status.${label.category}`);
  const task = useTaskWords(row);
  // the default statuses of the task's workflow, read once its moves name the workflow (a reader of the
  // organization's names only: the route is org:member); until then and after a failure a move names its status
  const [defaults, setDefaults] = useState<{ readonly workflow: string; readonly ids: ReadonlySet<string> } | null>(
    null,
  );
  const { target: targetName, status: statusName } = useTargetName(row, names, defaults?.ids ?? NO_DEFAULTS);
  const [read, setRead] = useState<Read>({ status: 'loading' });
  const [round, setRound] = useState(0);
  const [open, setOpen] = useState(false);
  const version = versionOf(row);
  // the moves, read for a writer once the person reaches for the button (focus, the pointer over it, a click), so the
  // page's own reads never wait beside them (06-web.md 12.2a), and again when the task changed; an answer for an
  // earlier version of the task is dropped (`live`)
  const [wanted, setWanted] = useState(false);
  const want = () => setWanted(true);
  // whether the open menu shows moves, and an answer that arrived meanwhile (shown once the menu closes)
  const showing = useRef(false);
  const later = useRef<Read | null>(null);
  useEffect(() => {
    if (!writer || !wanted) return;
    let live = true;
    // while the menu shows moves, a new answer waits until it closes: its items never shift under the pointer (a move
    // chosen from it the hub judges again, and refuses in words where it no longer holds)
    const answer = (next: Read) => {
      if (!live) return;
      if (showing.current) later.current = next;
      else setRead(next);
    };
    loadMoves(app.tasks, row.task_id).then(
      (moves) => answer({ status: 'ready', moves }),
      (failure: unknown) => answer({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, row.task_id, writer, wanted, version, round]);
  const workflow = read.status === 'ready' ? read.moves.workflow : null;
  const known = defaults?.workflow ?? null;
  // the workflow whose default statuses could not be read: its moves name their statuses
  const [unnamed, setUnnamed] = useState<string | null>(null);
  useEffect(() => {
    if (workflow === null || names === null || known === workflow) return;
    let live = true;
    loadDefaults(app.tasks, row.org_id, workflow).then(
      (ids) => live && setDefaults({ workflow, ids }),
      () => live && setUnnamed(workflow),
    );
    return () => {
      live = false;
    };
  }, [app, row.org_id, workflow, names, known]);
  // the menu shows the moves once their names are settled: while the default statuses of their workflow are read it
  // still says "Loading", so no item changes its name under the person (a default status is named by its category)
  const naming = workflow !== null && names !== null && known !== workflow && unnamed !== workflow;
  const view = useMemo<Read>(() => (naming ? { status: 'loading' } : read), [naming, read]);
  useEffect(() => {
    showing.current = open && view.status === 'ready';
  }, [open, view]);
  const moves = view.status === 'ready' ? view.moves.moves : NO_MOVES;
  const onOpenChange = (next: boolean) => {
    setOpen(next);
    if (next) return;
    showing.current = false;
    // the answer that came while the menu was open
    if (later.current !== null) {
      setRead(later.current);
      later.current = null;
    }
  };
  const drag = useDragDrop({
    targets: moves.map(targetOf),
    // a move by its transition's name, else by its target status
    targetName: (target) => targetName(moveOf(target)),
    itemName: () => task,
    blocked: (_item, target) => otherBlocks(moveOf(target)).map((item) => item.condition),
    asks: (_item, target) => needsResolution(moveOf(target)),
    // announced: the status the task comes into, as its lozenge shows it - never the transition's name
    words: {
      pending: (_item, target) => t('work.dnd.pending', { task, target: statusName(moveOf(target)) }),
      accepted: (_item, target) => t('work.dnd.accepted', { task, target: statusName(moveOf(target)) }),
    },
    refusal: {
      of: pageRefusal,
      text: (reason, conditions, _item, target) =>
        refusedText(t, { reason: reason as PageRefusal, conditions }, task, targetName(moveOf(target)), 'move'),
    },
    onMove: async (_item, target, resolution) => {
      try {
        await moveTask(app.tasks, row, moveOf(target), resolution ?? null);
      } catch (failure) {
        // the moves of the kept status, read again: the hub may answer them differently now. An accepted move needs no
        // such step - the store's new row changes the task's version, which reads the moves of the new status once
        setRound((value) => value + 1);
        throw failure;
      }
    },
  });
  const notice = useMemo<MenuNotice | undefined>(() => {
    if (view.status === 'loading') {
      return {
        key: 'loading',
        busy: true,
        content: (
          <li role="menuitem" aria-disabled="true" tabIndex={-1} className="px-4 py-2 text-sm text-theme-text-muted">
            {t('work.page.status.loading')}
          </li>
        ),
      };
    }
    if (view.status === 'error') {
      return {
        key: 'error',
        busy: false,
        content: (
          <li role="none" className="flex flex-col gap-1 px-4 py-2 text-sm text-theme-danger-text">
            <span data-testid={`${testId}.load-failed`} data-code={view.code}>
              {t('work.page.status.load-failed', { reason: error(view.code).title })}
            </span>
            <button
              type="button"
              role="menuitem"
              className="min-h-11 rounded border border-theme-border px-4 text-left text-theme-text"
              onClick={() => setRound((value) => value + 1)}
              data-testid={`${testId}.retry`}
            >
              {t('work.page.status.retry')}
            </button>
          </li>
        ),
      };
    }
    if (view.moves.moves.length > 0) return undefined;
    return {
      key: 'none',
      busy: false,
      content: (
        <li role="menuitem" aria-disabled="true" tabIndex={-1} className="px-4 py-2 text-sm text-theme-text-muted">
          {t('work.page.status.none')}
        </li>
      ),
    };
  }, [view, t, error, testId]);
  const lozenge = <Lozenge status={label} testId={`${testId}.lozenge`} spoken={!writer} />;
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid={testId}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        {writer ? (
          <MoveMenu
            drag={drag}
            item={row.task_id}
            from={HERE}
            testId={`${testId}.button`}
            face={
              <>
                {lozenge}
                <svg viewBox="0 0 16 16" className="h-4 w-4 text-theme-text-muted" aria-hidden="true" focusable="false">
                  <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                </svg>
              </>
            }
            name={t('work.page.status.change', { status: shown })}
            notice={notice}
            onReach={(opening) => {
              want();
              if (opening && read.status === 'error') setRound((value) => value + 1);
            }}
            onOpenChange={onOpenChange}
          />
        ) : (
          lozenge
        )}
        {drag.state.phase === 'pending' && <PendingMark testId={`${testId}.pending`} />}
        {beside}
      </div>
      {drag.asking !== null && (
        <ResolutionStep
          row={row}
          target={targetName(moveOf(drag.asking.to))}
          onMove={drag.answer}
          onCancel={drag.withdraw}
        />
      )}
      <Refusal drag={drag} testId={`${testId}.refused`} />
      <Announcer drag={drag} testId={`${testId}.live`} />
    </div>
  );
}
