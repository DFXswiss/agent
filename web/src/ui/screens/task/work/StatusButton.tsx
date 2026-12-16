// The status button of the task page (ADR-906 sections 1 and 10, "the status button with the transitions the hub
// answers"; work package WM-08). It shows the task's status as its lozenge - the own status by its name, the category
// for a default status and for a reader without the organization key (invariant 16) - and, for a writer, opens the
// moves the hub answers (`core/work/transitions.ts`): each move by its transition's name, else by its target status;
// a move whose conditions still fail stands in the menu with what it needs and cannot be chosen; a move that needs a
// resolution asks for one first (the organization's live resolutions, by their sealed names). No client judges a
// transition: the menu offers what the hub answered and nothing else.
//
// A chosen move is pending until the hub answers: the lozenge keeps the status the hub holds, a pending mark names the
// target, the button stays focusable and ignores activation (a disabled control would drop the focus). The hub's
// answer is shown as it is: the new status when it accepted, the old one with its refusal in words when it refused.
// The button keeps the focus through every step - after the menu closes, after the answer, after the refusal's
// dismissal - and a polite live region says each event once.
import { type KeyboardEvent, type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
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
  type Refused,
} from '../../../../core/work/transitions';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { PendingMark } from '../../../work/DragDrop';
import { useWorkNames } from '../../../work/hooks';
import { Lozenge } from '../../../work/Lozenge';
import { focusBack, RefusedNote, refusedText, Said, useSaid, useTaskWords } from './parts';
import '../../../../core/i18n/lazy/tickets';
import '../../../../core/i18n/lazy/work';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'error'; readonly code: string }
  | { readonly status: 'ready'; readonly moves: Moves };

const noNames = () => null;

const NO_DEFAULTS: ReadonlySet<string> = new Set();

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
              className="min-h-11 rounded border border-theme-border px-3"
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
        {read.status === 'ready' &&
          read.ids.map((resolution, index) => (
            <label key={resolution} className="flex min-h-11 items-center gap-2 text-sm text-theme-text">
              <input
                ref={index === 0 ? first : undefined}
                type="radio"
                name={`${id}-resolution`}
                value={resolution}
                checked={chosen === resolution}
                onChange={() => setChosen(resolution)}
                data-testid="task.status.resolution.option"
              />
              {/* a resolution whose name the reader cannot open has a neutral label (invariant 16) */}
              {names.resolutions.get(resolution) ?? t('work.page.resolution.unnamed', { number: index + 1 })}
            </label>
          ))}
      </fieldset>
      <div className="flex flex-wrap gap-2">
        <button
          type="submit"
          className="min-h-11 rounded bg-blue-700 px-3 text-sm text-white disabled:opacity-50"
          disabled={chosen === null}
          data-testid="task.status.resolution.move"
        >
          {t('work.page.resolution.move', { target })}
        </button>
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-3 text-sm"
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
  const menuId = useId();
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLUListElement>(null);
  const [read, setRead] = useState<Read>({ status: 'loading' });
  const [round, setRound] = useState(0);
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState<Move | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [refused, setRefused] = useState<{ readonly refused: Refused; readonly target: string } | null>(null);
  const [said, say] = useSaid();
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
  // the opened menu takes the focus: its first item, again once the moves are shown
  useEffect(() => {
    if (open) menu.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open, view]);
  useEffect(() => {
    showing.current = open && view.status === 'ready';
  }, [open, view]);
  const moves = useMemo(() => (view.status === 'ready' ? view.moves.moves : []), [view]);
  const close = (focus: boolean) => {
    setOpen(false);
    showing.current = false;
    // the answer that came while the menu was open
    if (later.current !== null) {
      setRead(later.current);
      later.current = null;
    }
    if (focus) button.current?.focus();
  };
  const go = async (move: Move, resolution: string | null) => {
    const target = targetName(move);
    // announced: the status the task comes into, as its lozenge shows it - never the transition's name
    const status = statusName(move);
    setAsking(null);
    setRefused(null);
    setPending(target);
    say(t('work.page.status.pending', { task, status }));
    button.current?.focus();
    try {
      await moveTask(app.tasks, row, move, resolution);
      say(t('work.page.status.accepted', { task, status }));
    } catch (failure) {
      const found = pageRefusal(failure);
      setRefused({ refused: found, target });
      say(refusedText(t, found, task, target, 'move'));
    } finally {
      setPending(null);
      // the moves of the new (or kept) status: read again
      setRound((value) => value + 1);
      focusBack(button.current, root.current);
    }
  };
  const choose = (move: Move) => {
    if (otherBlocks(move).length > 0) return;
    // a move that needs a resolution: the step that opens takes the focus itself (`ResolutionStep`)
    close(!needsResolution(move));
    if (needsResolution(move)) setAsking(move);
    else void go(move, null);
  };
  const onMenuKey = (event: KeyboardEvent<HTMLUListElement>) => {
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="menuitem"]')];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const steps: Record<string, number> = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 };
    if (event.key === 'Escape' || event.key === 'Tab') {
      if (event.key === 'Escape') event.preventDefault();
      close(event.key === 'Escape');
    } else if (event.key in steps) {
      event.preventDefault();
      items[(steps[event.key]! + items.length) % items.length]?.focus();
    }
  };
  const lozenge = <Lozenge status={label} testId={`${testId}.lozenge`} spoken={!writer} />;
  return (
    <div ref={root} className="relative flex min-w-0 flex-col gap-2" data-testid={testId}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
        {writer ? (
          <button
            ref={button}
            type="button"
            className="inline-flex min-h-11 items-center gap-1 rounded border border-theme-border px-2 hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:cursor-progress"
            aria-haspopup="menu"
            aria-expanded={open}
            aria-controls={open ? menuId : undefined}
            aria-label={t('work.page.status.change', { status: shown })}
            // while a move waits the button stays focusable and opens nothing (module comment)
            aria-disabled={pending !== null || undefined}
            onFocus={want}
            onPointerEnter={want}
            onClick={() => {
              want();
              if (pending !== null) return;
              if (open) close(false);
              else setOpen(true);
              setAsking(null);
              if (read.status === 'error') setRound((value) => value + 1);
            }}
            data-testid={`${testId}.button`}
            data-category={label.category}
          >
            {lozenge}
            <svg viewBox="0 0 16 16" className="h-4 w-4 text-theme-text-muted" aria-hidden="true" focusable="false">
              <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
          </button>
        ) : (
          lozenge
        )}
        {pending !== null && <PendingMark testId={`${testId}.pending`} />}
        {beside}
      </div>
      {open && (
        <ul
          ref={menu}
          id={menuId}
          role="menu"
          aria-label={t('work.page.status.menu', { task })}
          className="absolute left-0 top-12 z-40 flex min-w-[14rem] max-w-[calc(100vw-2rem)] flex-col rounded-lg border border-theme-border bg-theme-surface py-1 shadow-lg"
          onKeyDown={onMenuKey}
          onBlur={(event) => {
            // to the button: its click closes the menu itself
            const to = event.relatedTarget as Node | null;
            if (!event.currentTarget.contains(to) && to !== button.current) close(false);
          }}
          aria-busy={view.status === 'loading'}
          data-testid={`${testId}.menu`}
        >
          {view.status === 'loading' && (
            <li role="menuitem" aria-disabled="true" tabIndex={-1} className="px-3 py-2 text-sm text-theme-text-muted">
              {t('work.page.status.loading')}
            </li>
          )}
          {view.status === 'error' && (
            <li role="none" className="flex flex-col gap-1 px-3 py-2 text-sm text-theme-danger-text">
              <span data-testid={`${testId}.load-failed`} data-code={view.code}>
                {t('work.page.status.load-failed', { reason: error(view.code).title })}
              </span>
              <button
                type="button"
                role="menuitem"
                className="min-h-11 rounded border border-theme-border px-3 text-left text-theme-text"
                onClick={() => setRound((value) => value + 1)}
                data-testid={`${testId}.retry`}
              >
                {t('work.page.status.retry')}
              </button>
            </li>
          )}
          {view.status === 'ready' && moves.length === 0 && (
            <li role="menuitem" aria-disabled="true" tabIndex={-1} className="px-3 py-2 text-sm text-theme-text-muted">
              {t('work.page.status.none')}
            </li>
          )}
          {moves.map((move) => {
            const target = targetName(move);
            const blocked = otherBlocks(move);
            const needs = blocked.map((item) =>
              ['assignee_required', 'children_done'].includes(item.condition)
                ? t(`work.condition.${item.condition}`)
                : t('work.condition.other'),
            );
            return (
              <li key={`${move.transition ?? ''} ${move.to ?? move.category}`} role="none">
                <button
                  type="button"
                  role="menuitem"
                  className="flex min-h-11 w-full items-center gap-2 px-3 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:bg-theme-accent-surface focus-visible:outline-none aria-disabled:text-theme-text-muted aria-disabled:hover:bg-transparent"
                  aria-disabled={blocked.length > 0 || undefined}
                  onClick={() => choose(move)}
                  data-testid={`${testId}.move`}
                  data-category={move.category}
                  data-blocked={blocked.length > 0}
                >
                  {blocked.length > 0
                    ? t('work.page.status.blocked', { target, conditions: needs.join(', ') })
                    : target}
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {asking !== null && (
        <ResolutionStep
          row={row}
          target={targetName(asking)}
          onMove={(resolution) => void go(asking, resolution)}
          onCancel={() => {
            setAsking(null);
            button.current?.focus();
          }}
        />
      )}
      {refused !== null && (
        <RefusedNote
          text={refusedText(t, refused.refused, task, refused.target, 'move')}
          reason={refused.refused.reason}
          onDismiss={() => {
            setRefused(null);
            button.current?.focus();
          }}
          testId={`${testId}.refused`}
        />
      )}
      <Said said={said} testId={`${testId}.live`} />
    </div>
  );
}
