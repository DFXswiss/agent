// Drag and drop with its keyboard equivalent and its pending state (ADR-906 section 10; work package WM-06): the one
// behaviour of every place where a person moves work - the board's columns and rank (WM-20), the backlog's ranking and
// sprint planning (WM-21), the timeline's bars (WM-22), the status groups of the task list and, on the task page
// (WM-08), the status button and the children's rank arrows. No package builds a second one. Its state is
// `core/work/dnd.ts`; this module gives a page:
//
// - `useDragDrop`: the state, the move (`onMove`, the page's write of the hub) and what to announce; a place may name
//   the targets that still need something (`blocked`), a step it asks before a move (`asks`, then `answer` or
//   `withdraw`), its own words for a move (`words`) and its own reading of a refusal (`refusal`);
// - `DragHandle`: the control that lifts an item - by pointer and touch (it follows the pointer, a drop target under it
//   is marked) and by keyboard (Space or Enter lifts and drops, the arrow keys choose the target, Escape puts it back);
// - `MoveMenu`: "Move to …", the same move by a list of the targets, for every person and every device - also a
//   button with a face of its own (the status button) and a menu that says what it reads meanwhile (`notice`);
// - `KeyboardMenu`: the keyboard menu of `MoveMenu`, the one behaviour of every menu of choices (also a field's), with
//   a search above its first ten choices when it has more (`useMenuSearch`);
// - `dropZone`: the attributes of a target;
// - `Announcer`: the live region that says each step, the hub's answer and a refusal in words;
// - `PendingMark` and `Refusal`: the mark of an item on its way and the hub's refusal beside the item, back at its old
//   place;
// - `RefusalBox`: the refusal box `Refusal` shows, also for a write of a place that is no move (a field of the task
//   page, WM-08); `Announcer` says its words in the shared live region (`ui/a11y/LiveRegion.tsx`), as such a field does.
//
// After a drop the item holds its drop place with the pending mark until the hub answers; the page shows it there
// (`placeOf`) and changes no figure meanwhile. Accepted: the store holds the hub's answer and the item stands there.
// Refused: it stands at its old place with the reason (shown beside it, said once by the live region). The focus stays
// with the control the move came from, at the item's new place (the focus rule of `useDragDrop`); where that place hides
// its items (a collapsed group), with the place's own control (its header), which names the waiting item. While a move
// waits the controls stay focusable and ignore activation. Motion is only a colour and an outline, and none moves while the
// system asks for reduced motion.
import {
  type FocusEvent,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useId,
  useReducer,
  useRef,
  useState,
} from 'react';
import { formatNumber } from '../../core/i18n';
import { keepMove } from '../../core/store/slices/work';
import { type DragAction, type DragState, dragReducer, IDLE, refusalOf, stepTarget } from '../../core/work/dnd';
import { LiveRegion } from '../a11y/LiveRegion';
import { CONTENT_ID } from '../a11y/SkipLink';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useI18n } from '../i18n';
import { useAppEnvOrNull } from '../shell/context';
import '../../core/i18n/lazy/lists';
import '../../core/i18n/lazy/work';

/** The attribute that marks a drop target and names it. */
export const DROP_ATTRIBUTE = 'data-drop-target';

export interface DragDropOptions {
  /** The targets in their order (the keyboard's arrows step through them). */
  readonly targets: readonly string[];
  /** The name of a target in words. */
  readonly targetName: (target: string) => string;
  /** The name of an item in words (its key and title). */
  readonly itemName: (item: string) => string;
  /**
   * The page's write of the move; it resolves once the store holds the hub's answer, and throws the hub's refusal.
   * `detail`: the answer of the step the place asked before the move (`asks`), absent without one.
   */
  readonly onMove: (item: string, to: string, detail?: string) => Promise<void>;
  /**
   * The place's name in the store (the organization and the list): a move that waits or that the hub refused is kept
   * there while the place is not shown, and the place shows it again when it is shown again - also a refusal that
   * arrived meanwhile. Without it (or outside the app) the move lives as long as the place.
   */
  readonly place?: string;
  /**
   * Where the focus goes when the control of the moved item is not mounted at the item's place and no target names it
   * (a refusal kept from before, dismissed above a list that has no handles, or of an item the list does not show):
   * the place's named element for the item - its row's link - else the place itself (focusable with `tabindex=-1`).
   * Never the page's body; without it the focus stays where it is.
   */
  readonly focusFallback?: (item: string) => HTMLElement | null;
  /**
   * The conditions a move of `item` to `target` still needs, which no choice of the move can give (the hub's answer):
   * the menu shows such a target with what it needs and offers no choice of it. Without it every target can be chosen.
   */
  readonly blocked?: (item: string, target: string) => readonly string[];
  /**
   * Whether a move of `item` to `target` asks the place a step first (a resolution): the menu then opens the step
   * (`asking`) instead of moving, and the step moves with its answer (`answer`) or goes back (`withdraw`).
   */
  readonly asks?: (item: string, target: string) => boolean;
  /** The place's own words for a move that waits and one the hub accepted (default: "moved to …", "is now in …"). */
  readonly words?: {
    readonly pending: (item: string, to: string) => string;
    readonly accepted: (item: string, to: string) => string;
  };
  /** The place's own reading of a failed move and its words (default: `refusalOf` and `refusalText`). */
  readonly refusal?: {
    readonly of: (error: unknown) => { readonly reason: string; readonly conditions: readonly string[] };
    readonly text: (reason: string, conditions: readonly string[], item: string, target: string) => string;
  };
}

/** A move that waits for the step its place asks first (option `asks`). */
export interface Asking {
  readonly item: string;
  readonly from: string;
  readonly to: string;
}

export interface DragDrop {
  readonly state: DragState;
  /** What the live region says now. */
  readonly message: string;
  /** The number of the message: each message stands in a node of its own, so the same words said again are heard. */
  readonly round: number;
  /** The move whose step the place shows now (option `asks`), else null. */
  readonly asking: Asking | null;
  /** Opens the step of a move (option `asks`); nothing while a move waits. */
  readonly ask: (item: string, from: string, to: string) => void;
  /** Moves with the step's answer. */
  readonly answer: (detail: string) => void;
  /** Closes the step without a move; the focus goes back to the menu the move came from. */
  readonly withdraw: () => void;
  /** A refusal in words: the place's own (option `refusal`) or the shared ones. */
  readonly refusedWords: (reason: string, conditions: readonly string[], item: string, to: string) => string;
  readonly lift: (item: string, from: string) => void;
  readonly over: (target: string) => void;
  readonly drop: (target?: string) => void;
  readonly cancel: () => void;
  readonly dismiss: () => void;
  /**
   * The whole move at once: the menu's choice, or a control that moves an item one place (`via`, its kind: a rank
   * arrow). `detail`: the answer of the step the place asked first.
   */
  readonly move: (item: string, from: string, to: string, via?: ControlKind, detail?: string) => void;
  /** The ref of an item's control (its handle or its "Move to …"): the focus rule finds it at its new place. */
  readonly control: (kind: ControlKind, item: string) => (node: HTMLElement | null) => void;
  readonly options: DragDropOptions;
}

/** The controls of an item that move it - the focus returns to the one the move came from: its handle, its menu, its
 *  rank arrows (`up`, `down`) - and the control of a target that hides its items (`target`, keyed by the target: a
 *  collapsed group's header). */
export type ControlKind = 'handle' | 'menu' | 'up' | 'down' | 'target';

/** Whether the focus is lost: on the page's body (or nowhere), as after the focused control was unmounted. */
const focusLost = (): boolean => document.activeElement === null || document.activeElement === document.body;

/** The state and the move of one place (module comment). */
export function useDragDrop(options: DragDropOptions): DragDrop {
  const { t } = useI18n();
  const { itemName, targetName, onMove, words, refusal } = options;
  const refusedWords = (reason: string, conditions: readonly string[], item: string, to: string) =>
    refusal === undefined
      ? refusalText(t, reason, conditions, itemName(item), targetName(to))
      : refusal.text(reason, conditions, item, to);
  // The kept move (option `place`): the place starts from it, keeps every waiting or refused move in the store, and
  // follows the hub's answer to a move it waited for before it was shown again.
  const env = useAppEnvOrNull();
  const store = options.place === undefined || env === null ? null : env.app.store;
  const place = options.place ?? '';
  const [state, dispatch] = useReducer(dragReducer, undefined, () =>
    store === null ? IDLE : (store.getState().work.moves[place] ?? IDLE),
  );
  // A refusal kept from before is said once the place is shown: a live region that already holds its text when it
  // mounts is not announced, so the text is set after the mount.
  const [said, setSaid] = useState({ message: '', round: 0 });
  const setMessage = useCallback((message: string) => setSaid((was) => ({ message, round: was.round + 1 })), []);
  const kept = useRef(state);
  useEffect(() => {
    const first = kept.current;
    if (first.phase === 'refused') setMessage(refusedWords(first.reason, first.conditions, first.item, first.to));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only the state the place started from, once
  }, []);
  const latest = useRef(state);
  useEffect(() => {
    latest.current = state;
    if (store !== null) keepMove(store, place, state);
  }, [store, place, state]);
  // the hub answered a move this place waited for before it was shown again: it follows the kept move
  const latestWords = useRef(refusedWords);
  useEffect(() => {
    latestWords.current = refusedWords;
  });
  useEffect(() => {
    if (store === null) return undefined;
    return store.subscribe(() => {
      const now = store.getState().work.moves[place];
      const current = latest.current;
      // a kept refusal dismissed by another part of the same place (the list above its other groupings) goes here too
      if (current.phase === 'refused' && now === undefined) {
        dispatch({ type: 'dismiss' });
        return;
      }
      if (current.phase !== 'pending' || now === current) return;
      if (now === undefined) dispatch({ type: 'accepted' });
      else if (now.phase === 'refused') {
        dispatch({ type: 'refused', reason: now.reason, conditions: now.conditions });
        setMessage(latestWords.current(now.reason, now.conditions, now.item, now.to));
      }
    });
  }, [store, place, setMessage]);
  // The focus rule: a move keeps the keyboard where it was. A dropped item is shown at another place (and a refused one
  // back at its old place), so its control is mounted anew and the focus would fall to the page's body; the control
  // the move came from - the handle, or "Move to …" for a move from the menu - takes it again at its new place, once
  // after each step of the move (drop, the hub's answer, a refusal, its dismissal, a cancel), and whenever it is
  // mounted anew while the focus is lost. A control the person moved the focus to on purpose keeps it.
  // The two halves have their own jobs: the effect acts after each step on the control as it is mounted then (a step
  // that leaves it in place but loses the focus, as "Dismiss" going away); the ref of a control acts once, when it is
  // mounted - also a render after the step, as an item that is shown only later (a collapsed group, a list window).
  // Each control's ref is the same function in every render, so React calls it only when the control mounts or goes.
  // A target that hides its items (a collapsed group) registers its own control (`target`, its header): while the
  // item stands there, its control is not shown, and the focus goes to that target's control, which names the waiting
  // item - after the drop and after the hub accepted. The focus parked there is still the move's: when the item is
  // shown again (a refusal puts it back at its old place) its control takes the focus back.
  // A refusal the place starts from (kept while the person was away) names no control yet: its dismissal names the
  // item's handle at its old place, and where no control and no target is mounted the place's `focusFallback` takes the
  // focus (parked there as well, so the item's control takes it once it is mounted).
  const fallback = useRef(options.focusFallback);
  useEffect(() => {
    fallback.current = options.focusFallback;
  });
  const controls = useRef(new Map<string, HTMLElement>());
  const wanted = useRef<string | null>(null);
  const parked = useRef<HTMLElement | null>(null);
  const standsAt = useRef<string | null>(null);
  const focusFree = () => focusLost() || (parked.current !== null && document.activeElement === parked.current);
  const [refs] = useState(() => new Map<string, (node: HTMLElement | null) => void>());
  const control = (kind: ControlKind, item: string) => {
    const key = `${kind} ${item}`;
    const known = refs.get(key);
    if (known !== undefined) return known;
    const ref = (node: HTMLElement | null) => {
      if (node === null) {
        controls.current.delete(key);
        return;
      }
      controls.current.set(key, node);
      if (wanted.current === key && focusFree()) {
        node.focus();
        parked.current = null;
      }
    };
    refs.set(key, ref);
    return ref;
  };
  useEffect(() => {
    const key = wanted.current;
    if (key === null) return;
    // where the item stands now: its drop place while it waits and after the hub accepted, else its old place
    if (state.phase === 'pending') standsAt.current = state.to;
    else if (state.phase === 'refused') standsAt.current = state.from;
    if (focusFree()) {
      const own = controls.current.get(key);
      const target = standsAt.current === null ? undefined : controls.current.get(`target ${standsAt.current}`);
      if (own !== undefined) {
        own.focus();
        parked.current = null;
      } else if (target !== undefined) {
        target.focus();
        parked.current = target;
      } else {
        const named = fallback.current?.(key.slice(key.indexOf(' ') + 1)) ?? null;
        if (named !== null) {
          named.focus();
          parked.current = named;
        }
      }
    }
    if (state.phase === 'idle') {
      wanted.current = null;
      parked.current = null;
      standsAt.current = null;
    }
  }, [state]);

  const send = (item: string, to: string, detail?: string) => {
    setMessage(
      words === undefined
        ? t('work.dnd.pending', { task: itemName(item), target: targetName(to) })
        : words.pending(item, to),
    );
    // the hub's answer reaches the kept move also after the place was left - never a store of a later sign-in
    const generation = store?.generation;
    const settle = (action: DragAction) => {
      const now = store?.getState().work.moves[place];
      if (store !== null && store.generation === generation && now?.phase === 'pending' && now.item === item) {
        keepMove(store, place, dragReducer(now, action));
      }
    };
    (detail === undefined ? onMove(item, to) : onMove(item, to, detail)).then(
      () => {
        settle({ type: 'accepted' });
        dispatch({ type: 'accepted' });
        setMessage(
          words === undefined
            ? t('work.dnd.accepted', { task: itemName(item), target: targetName(to) })
            : words.accepted(item, to),
        );
      },
      (error: unknown) => {
        const found = refusal === undefined ? refusalOf(error) : refusal.of(error);
        settle({ type: 'refused', ...found });
        dispatch({ type: 'refused', ...found });
        setMessage(refusedWords(found.reason, found.conditions, item, to));
      },
    );
  };
  const lift = (item: string, from: string) => {
    if (state.phase === 'pending') return;
    wanted.current = `handle ${item}`;
    dispatch({ type: 'lift', item, from });
    setMessage(t('work.dnd.lifted', { task: itemName(item), target: targetName(from) }));
  };
  const over = (target: string) => {
    if (state.phase !== 'lifted' || state.over === target) return;
    dispatch({ type: 'over', target });
    setMessage(t('work.dnd.over', { target: targetName(target) }));
  };
  const drop = (target?: string) => {
    if (state.phase !== 'lifted') return;
    const to = target ?? state.over;
    dispatch({ type: 'drop', target: to });
    if (to === state.from) setMessage(t('work.dnd.cancelled', { task: itemName(state.item) }));
    else send(state.item, to);
  };
  const cancel = () => {
    if (state.phase !== 'lifted') return;
    dispatch({ type: 'cancel' });
    setMessage(t('work.dnd.cancelled', { task: itemName(state.item) }));
  };
  const dismiss = () => {
    // a refusal kept from before: no step of this place named the control yet - the item's handle at its old place
    if (state.phase === 'refused' && wanted.current === null) {
      wanted.current = `handle ${state.item}`;
      standsAt.current = state.from;
    }
    dispatch({ type: 'dismiss' });
  };
  const move = (item: string, from: string, to: string, via: ControlKind = 'menu', detail?: string) => {
    if (state.phase === 'pending' || to === from) return;
    wanted.current = `${via} ${item}`;
    dispatch({ type: 'lift', item, from });
    dispatch({ type: 'drop', target: to });
    send(item, to, detail);
  };
  // the step a place asks before a move (option `asks`): it holds the focus itself while it is open; its answer moves
  // (the focus rule then gives the focus back to the menu the move came from), and going back gives it back at once
  const [asking, setAsking] = useState<Asking | null>(null);
  const ask = (item: string, from: string, to: string) => {
    if (state.phase !== 'pending') setAsking({ item, from, to });
  };
  const answer = (detail: string) => {
    if (asking === null) return;
    setAsking(null);
    move(asking.item, asking.from, asking.to, 'menu', detail);
  };
  const withdraw = () => {
    if (asking === null) return;
    setAsking(null);
    controls.current.get(`menu ${asking.item}`)?.focus();
  };
  const { message, round } = said;
  return {
    state,
    message,
    round,
    asking,
    ask,
    answer,
    withdraw,
    refusedWords,
    lift,
    over,
    drop,
    cancel,
    dismiss,
    move,
    control,
    options,
  };
}

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** The conditions of the workflow a move needs, in words: each known one by its name, any other as one of the workflow. */
export function conditionWords(t: Translate, conditions: readonly string[]): string {
  const named = conditions.map((code) =>
    ['assignee_required', 'resolution_required', 'children_done'].includes(code)
      ? t(`work.condition.${code}`)
      : t('work.condition.other'),
  );
  return named.length > 0 ? named.join(', ') : t('work.condition.other');
}

/** The hub's refusal in words. */
export function refusalText(
  t: Translate,
  reason: string,
  conditions: readonly string[],
  task: string,
  target: string,
): string {
  return t(`work.dnd.refused.${reason}`, { task, target, conditions: conditionWords(t, conditions) });
}

/** The attributes of a drop target: its name for the pointer's search and whether the lifted item is over it. */
export function dropZone(drag: DragDrop, target: string): Record<string, string | undefined> {
  const over = drag.state.phase === 'lifted' && drag.state.over === target && drag.state.from !== target;
  return { [DROP_ATTRIBUTE]: target, 'data-drop-over': over ? 'true' : undefined };
}

/** The classes of a drop target while the lifted item is over it (an outline, no motion). */
export const DROP_OVER =
  'data-[drop-over=true]:bg-theme-accent-surface data-[drop-over=true]:outline-dashed data-[drop-over=true]:outline-2 data-[drop-over=true]:outline-theme-accent-border-strong';

function targetAt(x: number, y: number): string | null {
  const found = document.elementFromPoint(x, y)?.closest(`[${DROP_ATTRIBUTE}]`);
  return found?.getAttribute(DROP_ATTRIBUTE) ?? null;
}

/** The handle that lifts `item` from `from`, by pointer, touch and keyboard (module comment). */
export function DragHandle({
  drag,
  item,
  from,
  testId = 'work.dnd.handle',
}: {
  readonly drag: DragDrop;
  readonly item: string;
  readonly from: string;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const describedBy = useId();
  const [ghost, setGhost] = useState<{ x: number; y: number } | null>(null);
  const lifted = drag.state.phase === 'lifted' && drag.state.item === item;
  const busy = drag.state.phase === 'pending';
  const { targets } = drag.options;

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === ' ' || event.key === 'Enter') {
      event.preventDefault();
      // while a move waits nothing is lifted, and `lift` refuses: the waiting handle ignores the key
      if (lifted) drag.drop();
      else drag.lift(item, from);
    } else if (lifted && (event.key === 'ArrowDown' || event.key === 'ArrowRight')) {
      event.preventDefault();
      drag.over(stepTarget(targets, (drag.state as { over: string }).over, 1));
    } else if (lifted && (event.key === 'ArrowUp' || event.key === 'ArrowLeft')) {
      event.preventDefault();
      drag.over(stepTarget(targets, (drag.state as { over: string }).over, -1));
    } else if (lifted && event.key === 'Escape') {
      event.preventDefault();
      drag.cancel();
    }
  };
  const onPointerDown = (event: PointerEvent<HTMLButtonElement>) => {
    if (busy || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.lift(item, from);
    setGhost({ x: event.clientX, y: event.clientY });
  };
  const onPointerMove = (event: PointerEvent<HTMLButtonElement>) => {
    if (ghost === null) return;
    setGhost({ x: event.clientX, y: event.clientY });
    const target = targetAt(event.clientX, event.clientY);
    if (target !== null) drag.over(target);
  };
  const onPointerUp = (event: PointerEvent<HTMLButtonElement>) => {
    if (ghost === null) return;
    setGhost(null);
    const target = targetAt(event.clientX, event.clientY);
    if (target === null) drag.cancel();
    else drag.drop(target);
  };
  const onPointerCancel = () => {
    if (ghost === null) return;
    setGhost(null);
    drag.cancel();
  };
  return (
    <>
      <button
        ref={drag.control('handle', item)}
        type="button"
        className={`flex h-11 w-11 shrink-0 cursor-grab touch-none items-center justify-center rounded text-theme-text-subtle hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:cursor-not-allowed aria-disabled:opacity-50 ${lifted ? 'cursor-grabbing bg-theme-accent-surface text-theme-accent-text' : ''}`}
        aria-label={t('work.dnd.handle', { task: drag.options.itemName(item) })}
        aria-describedby={describedBy}
        aria-pressed={lifted}
        // while a move waits the handle stays focusable (a disabled control would drop the focus) and ignores activation
        aria-disabled={busy || undefined}
        onKeyDown={onKeyDown}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
        onBlur={() => {
          if (lifted && ghost === null) drag.cancel();
        }}
        data-testid={testId}
        data-lifted={lifted}
      >
        <svg aria-hidden="true" viewBox="0 0 24 24" className="h-4 w-4 fill-current">
          {[9, 15].flatMap((x) => [6, 12, 18].map((y) => <circle key={`${x} ${y}`} cx={x} cy={y} r="1.5" />))}
        </svg>
      </button>
      <span id={describedBy} className="sr-only">
        {t('work.dnd.instructions')}
      </span>
      {ghost !== null && lifted && (
        <span
          className="pointer-events-none fixed z-50 max-w-[16rem] -translate-y-1/2 translate-x-3 truncate rounded border border-theme-accent-border-strong bg-theme-surface px-2 py-1 text-sm text-theme-text shadow-lg"
          style={{ left: ghost.x, top: ghost.y }}
          aria-hidden="true"
          data-testid="work.dnd.ghost"
        >
          {drag.options.itemName(item)}
        </span>
      )}
    </>
  );
}

/** The items of a menu of `KeyboardMenu`: the ones it focuses and steps through. */
const MENU_ITEMS = '[role="menuitem"],[role="menuitemradio"]';

/** The search of a menu with more than ten choices: what it searches for, and how many choices match and stand there. */
export interface MenuSearch {
  readonly query: string;
  readonly onQuery: (query: string) => void;
  readonly shown: number;
  readonly total: number;
}

/**
 * The choices a menu shows: all of them up to ten, else the first ten that match the search (`KeyboardMenu`), as the
 * searchable picker of a dialog (`ui/lists/Picker.tsx`). `clear` empties the search: a menu opens without one.
 */
export function useMenuSearch<T>(
  items: readonly T[],
  text: (item: T) => string,
): { readonly shown: readonly T[]; readonly search: MenuSearch | undefined; readonly clear: () => void } {
  const { locale } = useI18n();
  const [query, setQuery] = useState('');
  const clear = useCallback(() => setQuery(''), []);
  if (items.length <= OVERVIEW_LIMIT) return { shown: items, search: undefined, clear };
  const needle = query.trim().toLocaleLowerCase(locale);
  const matches = items.filter((item) => text(item).toLocaleLowerCase(locale).includes(needle));
  const shown = matches.slice(0, OVERVIEW_LIMIT);
  return { shown, search: { query, onQuery: setQuery, shown: shown.length, total: matches.length }, clear };
}

/**
 * The keyboard menu of "Move to …", the one behaviour of every menu of choices (also a field's): it takes the focus
 * when it opens - its checked item, else its first one - and again when `focusKey` changes (what it shows was read
 * meanwhile); the arrow keys step through its items (round at the ends), Home and End go to the first and the last;
 * Escape closes it and gives the focus back to its button (`onClose(true)`); it closes when the focus leaves it for
 * anything but its button (`onClose(false)`), whose click closes it itself. With `search` a search field stands above the
 * items and takes the focus when the menu opens: the arrow down leads from it to the first item, the arrow up back.
 */
export function KeyboardMenu({
  id,
  label,
  button,
  onClose,
  focusKey = '',
  busy,
  search,
  className,
  testId,
  children,
}: {
  readonly id: string;
  readonly label: string;
  readonly button: RefObject<HTMLButtonElement | null>;
  readonly onClose: (focus: boolean) => void;
  readonly focusKey?: string | undefined;
  readonly busy?: boolean | undefined;
  readonly search?: MenuSearch | undefined;
  readonly className: string;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  const { t, locale } = useI18n();
  const menu = useRef<HTMLUListElement>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (field.current !== null) {
      field.current.focus();
      return;
    }
    const items = [...menu.current!.querySelectorAll<HTMLElement>(MENU_ITEMS)];
    (items.find((item) => item.getAttribute('aria-checked') === 'true') ?? items[0])?.focus();
  }, [focusKey]);
  const onKeyDown = (event: KeyboardEvent<HTMLUListElement>) => {
    const items = [...event.currentTarget.querySelectorAll<HTMLElement>(MENU_ITEMS)];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const steps: Record<string, number> = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 };
    if (event.key === 'Escape') {
      event.preventDefault();
      onClose(true);
    } else if (event.key === 'ArrowUp' && at === 0 && field.current !== null) {
      event.preventDefault();
      field.current.focus();
    } else if (event.key in steps) {
      event.preventDefault();
      items[(steps[event.key]! + items.length) % items.length]?.focus();
    }
  };
  const onBlur = (event: FocusEvent<HTMLElement>) => {
    const to = event.relatedTarget as Node | null;
    if (!event.currentTarget.contains(to) && to !== button.current) onClose(false);
  };
  if (search === undefined)
    return (
      <ul
        ref={menu}
        id={id}
        role="menu"
        aria-label={label}
        aria-busy={busy}
        className={className}
        onKeyDown={onKeyDown}
        onBlur={onBlur}
        data-testid={testId}
      >
        {children}
      </ul>
    );
  return (
    <div id={id} className={className} onBlur={onBlur}>
      <input
        ref={field}
        type="search"
        className="mx-2 my-1 min-h-11 min-w-0 rounded border border-theme-border bg-theme-surface px-2 text-sm text-theme-text"
        aria-label={`${label}: ${t('lists.picker.search')}`}
        placeholder={t('lists.picker.search')}
        value={search.query}
        onChange={(event) => search.onQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Escape') {
            event.preventDefault();
            onClose(true);
          } else if (event.key === 'ArrowDown') {
            event.preventDefault();
            menu.current?.querySelector<HTMLElement>(MENU_ITEMS)?.focus();
          }
        }}
        data-testid={`${testId}.search`}
      />
      {search.shown > 0 && (
        <ul ref={menu} role="menu" aria-label={label} aria-busy={busy} onKeyDown={onKeyDown} data-testid={testId}>
          {children}
        </ul>
      )}
      <p className="px-4 py-2 text-xs text-theme-text-muted empty:hidden" role="status" data-testid={`${testId}.found`}>
        {search.total === 0
          ? t('lists.picker.none')
          : search.total > search.shown
            ? t('lists.picker.more', {
                shown: formatNumber(search.shown, locale),
                total: formatNumber(search.total, locale),
              })
            : ''}
      </p>
    </div>
  );
}

/** What a menu says in place of its targets while it has none to offer yet (they are read, their read failed, none). */
export interface MenuNotice {
  /** Changes when the notice does: the menu gives the focus to its first item again. */
  readonly key: string;
  /** Whether the targets are being read (`aria-busy`). */
  readonly busy: boolean;
  /** The items of the notice (`li` elements of the menu). */
  readonly content: ReactNode;
}

/** "Move to …": the same move as a drag, by a list of the targets (module comment). */
export function MoveMenu({
  drag,
  item,
  from,
  testId = 'work.dnd.menu',
  face,
  name,
  notice,
  onReach,
  onOpenChange,
  align = 'start',
}: {
  readonly drag: DragDrop;
  readonly item: string;
  readonly from: string;
  readonly testId?: string;
  /** What the button shows in place of "Move to …" (the status's lozenge), framed as a field. */
  readonly face?: ReactNode;
  /** The button's accessible name in place of "Move to … – {task}" (it starts with the words `face` shows). */
  readonly name?: string;
  /** What the menu says in place of the targets (`MenuNotice`); while there is one the button opens the menu. */
  readonly notice?: MenuNotice | undefined;
  /** The person reaches for the button - its focus, the pointer over it, a click (`opening` the click that opens). */
  readonly onReach?: (opening: boolean) => void;
  /** The menu opened or closed. */
  readonly onOpenChange?: (open: boolean) => void;
  /** The edge the open menu keeps with its button: `end` for a button at the right end of a line, so the menu opens
   *  towards the page and not past the screen's edge (as `ActionGroup` and the account menu); default `start`. */
  readonly align?: 'start' | 'end';
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const menuId = useId();
  const button = useRef<HTMLButtonElement | null>(null);
  const choices = drag.options.targets.filter((target) => target !== from);
  const { shown, search, clear } = useMenuSearch(choices, drag.options.targetName);
  const busy = drag.state.phase === 'pending';
  const register = drag.control('menu', item);
  // one function while the control is the same: React calls it only when the button mounts or goes (the focus rule)
  const attach = useCallback(
    (node: HTMLButtonElement | null) => {
      button.current = node;
      register(node);
    },
    [register],
  );
  const show = (next: boolean) => {
    setOpen(next);
    clear();
    onOpenChange?.(next);
  };
  const close = (focus: boolean) => {
    show(false);
    if (focus) button.current?.focus();
  };
  const blockedBy = (target: string) => drag.options.blocked?.(item, target) ?? [];
  const choose = (target: string) => {
    // a target that still needs something is shown with it and cannot be chosen
    if (blockedBy(target).length > 0) return;
    // a move that asks a step first: the step takes the focus itself
    const asks = drag.options.asks?.(item, target) === true;
    close(!asks);
    if (asks) drag.ask(item, from, target);
    else drag.move(item, from, target);
  };
  return (
    <span className="relative inline-flex">
      <button
        ref={attach}
        type="button"
        className={
          face === undefined
            ? 'min-h-11 rounded px-2 text-sm text-theme-accent-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus disabled:opacity-50 aria-disabled:opacity-50'
            : 'inline-flex min-h-11 items-center gap-1 rounded border border-theme-border px-2 hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:cursor-progress'
        }
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={name ?? t('work.dnd.menu.label', { task: drag.options.itemName(item) })}
        // while a move waits the button stays focusable (a disabled control would drop the focus) and opens nothing
        aria-disabled={busy || undefined}
        disabled={notice === undefined && choices.length === 0}
        onFocus={() => onReach?.(false)}
        onPointerEnter={() => onReach?.(false)}
        onClick={() => {
          onReach?.(!open);
          if (busy) return;
          // the button closes the step a move of its item asked for
          if (drag.asking?.item === item) drag.withdraw();
          show(!open);
        }}
        data-testid={testId}
      >
        {face ?? t('work.dnd.menu')}
      </button>
      {open && (
        <KeyboardMenu
          id={menuId}
          label={t('work.dnd.menu.list', { task: drag.options.itemName(item) })}
          button={button}
          onClose={close}
          focusKey={notice?.key}
          busy={notice?.busy}
          search={notice === undefined ? search : undefined}
          className={`absolute ${align === 'end' ? 'right-0' : 'left-0'} top-full z-40 mt-1 flex min-w-[12rem] flex-col rounded-lg border border-theme-border bg-theme-surface py-1 shadow-lg`}
          testId={`${testId}.list`}
        >
          {notice !== undefined
            ? notice.content
            : shown.map((target) => {
                const needs = blockedBy(target);
                const named = drag.options.targetName(target);
                return (
                  <li key={target} role="none">
                    <button
                      type="button"
                      role="menuitem"
                      className={`flex min-h-11 w-full items-center px-4 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:bg-theme-accent-surface focus-visible:outline-none${needs.length > 0 ? ' aria-disabled:text-theme-text-muted aria-disabled:hover:bg-transparent' : ''}`}
                      aria-disabled={needs.length > 0 || undefined}
                      onClick={() => choose(target)}
                      data-testid={`${testId}.item`}
                      data-target={target}
                    >
                      {needs.length > 0
                        ? t('work.dnd.menu.blocked', { target: named, conditions: conditionWords(t, needs) })
                        : named}
                    </button>
                  </li>
                );
              })}
        </KeyboardMenu>
      )}
    </span>
  );
}

/**
 * The live region of a place: it says each step of a move, the hub's answer and a refusal - each in a node of its own,
 * so the same words said again (the same refusal twice) are heard again.
 */
export function Announcer({ drag, testId = 'work.dnd.live' }: { readonly drag: DragDrop; readonly testId?: string }) {
  return <LiveRegion text={drag.message} round={drag.round} testId={testId} />;
}

/** The mark of an item whose move waits for the hub. */
export function PendingMark({ testId = 'work.dnd.pending' }: { readonly testId?: string }) {
  const { t } = useI18n();
  return (
    <span
      className="inline-flex items-center gap-1 rounded border border-dashed border-theme-accent-border-strong px-2 text-xs font-medium text-theme-accent-text"
      data-testid={testId}
    >
      <span
        className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-theme-accent-text motion-reduce:animate-none"
        aria-hidden="true"
      />
      {t('work.dnd.pending.mark')}
    </span>
  );
}

/** The phone's bottom navigation (`ui/responsive/BottomNav.tsx`), which covers the bottom of the viewport below `md`. */
const BOTTOM_NAV = '[data-testid="shell.bottom"]';
/** Room kept between a refusal brought into view and the bottom navigation (CSS pixels). */
const BOTTOM_GAP = 8;
/** How long at most a refusal that appeared follows the changes of the page's size to stay in view (ms). */
export const SETTLE_MS = 10_000;
/**
 * The person's own scrolling, which ends that following at once: the wheel, a touch, the keyboard, and a press of any
 * pointer button (`pointerdown` also fires for the middle button of autoscroll and for a press on a scrollbar).
 */
const PERSON_SCROLLS = ['wheel', 'touchmove', 'keydown', 'pointerdown'] as const;

/**
 * Brings a refusal into view where it is not: the nearest scroll that shows it whole above the bottom navigation of a
 * phone (its height is the scroll margin below the refusal; the navigation is hidden - height 0 - from `md`).
 */
export function showAboveBottomNav(element: HTMLElement | null): void {
  // jsdom has no `scrollIntoView`
  if (element === null || typeof element.scrollIntoView !== 'function') return;
  const nav = document.querySelector<HTMLElement>(BOTTOM_NAV);
  const inset = nav === null ? 0 : nav.getBoundingClientRect().height;
  element.style.scrollMarginBottom = `${inset + BOTTOM_GAP}px`;
  element.scrollIntoView({ block: 'nearest' });
}

/** The hub's refusal of a move, beside the item at its old place, with "Dismiss". It brings itself into view when it
 *  appears - the hub's answer, or the place shown again with a kept refusal - above a phone's bottom navigation. */
export function Refusal({ drag, testId = 'work.dnd.refused' }: { readonly drag: DragDrop; readonly testId?: string }) {
  const box = useRef<HTMLDivElement>(null);
  const shown = drag.state.phase === 'refused' ? `${drag.state.item} ${drag.state.to} ${drag.state.reason}` : '';
  useEffect(() => {
    if (shown === '') return;
    const element = box.current;
    showAboveBottomNav(element);
    // the place may still change above it once it is shown again (the status groups render their rows after the kept
    // refusal): every change of the page's size brings the refusal into view again - until the person scrolls, presses a
    // pointer button or uses the keyboard (their view is theirs then), at the latest after `SETTLE_MS`
    if (element === null || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => showAboveBottomNav(element));
    // the page's content column (`CONTENT_ID` of the shell) changes its height when the place above the refusal grows or
    // a part above it closes; the body only where the shell has no such column (the shell's grid keeps its height)
    observer.observe(document.getElementById(CONTENT_ID) ?? document.body);
    const stop = () => {
      observer.disconnect();
      for (const kind of PERSON_SCROLLS) window.removeEventListener(kind, stop, true);
    };
    for (const kind of PERSON_SCROLLS) window.addEventListener(kind, stop, true);
    const settled = setTimeout(stop, SETTLE_MS);
    return () => {
      clearTimeout(settled);
      stop();
    };
  }, [shown]);
  if (drag.state.phase !== 'refused') return null;
  const { item, to, reason, conditions } = drag.state;
  // shown, not announced: the place's live region (`Announcer`) says the refusal once
  return (
    <RefusalBox
      box={box}
      text={drag.refusedWords(reason, conditions, item, to)}
      reason={reason}
      item={item}
      onDismiss={drag.dismiss}
      testId={testId}
    />
  );
}

/** A refusal in words with "Dismiss" (`onDismiss`): the box of `Refusal`, also beside a control whose write is no move. */
export function RefusalBox({
  text,
  reason,
  item,
  onDismiss,
  testId,
  box,
}: {
  readonly text: string;
  readonly reason: string;
  readonly item?: string;
  readonly onDismiss: () => void;
  readonly testId: string;
  readonly box?: RefObject<HTMLDivElement>;
}) {
  const { t } = useI18n();
  return (
    <div
      ref={box}
      className="flex flex-wrap items-center gap-2 rounded border border-theme-danger-border bg-theme-danger-surface px-4 py-2 text-sm text-theme-danger-text"
      data-testid={testId}
      data-reason={reason}
      data-item={item}
    >
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{text}</span>
      <button
        type="button"
        className="min-h-11 rounded px-2 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
        onClick={onDismiss}
        data-testid={`${testId}.dismiss`}
      >
        {t('work.dnd.dismiss')}
      </button>
    </div>
  );
}

/** A drop target's frame: its children and the attributes and look of a target. */
export function DropTarget({
  drag,
  target,
  className = '',
  children,
}: {
  readonly drag: DragDrop;
  readonly target: string;
  readonly className?: string;
  readonly children: ReactNode;
}) {
  return (
    <div className={`rounded ${DROP_OVER} ${className}`} {...dropZone(drag, target)}>
      {children}
    </div>
  );
}
