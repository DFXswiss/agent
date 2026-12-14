// Drag and drop with its keyboard equivalent and its pending state (ADR-906 section 10; work package WM-06): the one
// behaviour of every place where a person moves work - the board's columns and rank (WM-20), the backlog's ranking and
// sprint planning (WM-21), the timeline's bars (WM-22) and, from this package on, the status groups of the task list.
// No package builds a second one. Its state is `core/work/dnd.ts`; this module gives a page:
//
// - `useDragDrop`: the state, the move (`onMove`, the page's write of the hub) and what to announce;
// - `DragHandle`: the control that lifts an item - by pointer and touch (it follows the pointer, a drop target under it
//   is marked) and by keyboard (Space or Enter lifts and drops, the arrow keys choose the target, Escape puts it back);
// - `MoveMenu`: "Move to …", the same move by a list of the targets, for every person and every device;
// - `dropZone`: the attributes of a target;
// - `Announcer`: the live region that says each step, the hub's answer and a refusal in words;
// - `PendingMark` and `Refusal`: the mark of an item on its way and the hub's refusal beside the item, back at its old
//   place.
//
// After a drop the item holds its drop place with the pending mark until the hub answers; the page shows it there
// (`placeOf`) and changes no figure meanwhile. Accepted: the store holds the hub's answer and the item stands there.
// Refused: it stands at its old place with the reason (shown beside it, said once by the live region). The focus stays
// with the control the move came from, at the item's new place (the focus rule of `useDragDrop`); where that place hides
// its items (a collapsed group), with the place's own control (its header), which names the waiting item. While a move
// waits the controls stay focusable and ignore activation. Motion is only a colour and an outline, and none moves while the
// system asks for reduced motion.
import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useReducer,
  useRef,
  useState,
} from 'react';
import { keepMove } from '../../core/store/slices/work';
import { type DragAction, type DragState, dragReducer, IDLE, refusalOf, stepTarget } from '../../core/work/dnd';
import { useI18n } from '../i18n';
import { useAppEnvOrNull } from '../shell/context';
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
  /** The page's write of the move; it resolves once the store holds the hub's answer, and throws the hub's refusal. */
  readonly onMove: (item: string, to: string) => Promise<void>;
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
}

export interface DragDrop {
  readonly state: DragState;
  /** What the live region says now. */
  readonly message: string;
  readonly lift: (item: string, from: string) => void;
  readonly over: (target: string) => void;
  readonly drop: (target?: string) => void;
  readonly cancel: () => void;
  readonly dismiss: () => void;
  /** The whole move at once: the menu's choice. */
  readonly move: (item: string, from: string, to: string) => void;
  /** The ref of an item's control (its handle or its "Move to …"): the focus rule finds it at its new place. */
  readonly control: (kind: ControlKind, item: string) => (node: HTMLElement | null) => void;
  readonly options: DragDropOptions;
}

/** The controls of an item that move it - the focus returns to the one the move came from - and the control of a
 *  target that hides its items (`target`, keyed by the target: a collapsed group's header). */
export type ControlKind = 'handle' | 'menu' | 'target';

/** Whether the focus is lost: on the page's body (or nowhere), as after the focused control was unmounted. */
const focusLost = (): boolean => document.activeElement === null || document.activeElement === document.body;

/** The state and the move of one place (module comment). */
export function useDragDrop(options: DragDropOptions): DragDrop {
  const { t } = useI18n();
  const { itemName, targetName, onMove } = options;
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
  const [message, setMessage] = useState('');
  const kept = useRef(state);
  useEffect(() => {
    const first = kept.current;
    if (first.phase === 'refused') {
      setMessage(refusalText(t, first.reason, first.conditions, itemName(first.item), targetName(first.to)));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only the state the place started from, once
  }, []);
  const latest = useRef(state);
  useEffect(() => {
    latest.current = state;
    if (store !== null) keepMove(store, place, state);
  }, [store, place, state]);
  // the hub answered a move this place waited for before it was shown again: it follows the kept move
  const said = useRef({ t, itemName, targetName });
  useEffect(() => {
    said.current = { t, itemName, targetName };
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
        const words = said.current;
        dispatch({ type: 'refused', reason: now.reason, conditions: now.conditions });
        setMessage(
          refusalText(words.t, now.reason, now.conditions, words.itemName(now.item), words.targetName(now.to)),
        );
      }
    });
  }, [store, place]);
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

  const send = (item: string, to: string) => {
    setMessage(t('work.dnd.pending', { task: itemName(item), target: targetName(to) }));
    // the hub's answer reaches the kept move also after the place was left - never a store of a later sign-in
    const generation = store?.generation;
    const settle = (action: DragAction) => {
      const now = store?.getState().work.moves[place];
      if (store !== null && store.generation === generation && now?.phase === 'pending' && now.item === item) {
        keepMove(store, place, dragReducer(now, action));
      }
    };
    onMove(item, to).then(
      () => {
        settle({ type: 'accepted' });
        dispatch({ type: 'accepted' });
        setMessage(t('work.dnd.accepted', { task: itemName(item), target: targetName(to) }));
      },
      (error: unknown) => {
        const refusal = refusalOf(error);
        settle({ type: 'refused', ...refusal });
        dispatch({ type: 'refused', ...refusal });
        setMessage(refusalText(t, refusal.reason, refusal.conditions, itemName(item), targetName(to)));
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
  const move = (item: string, from: string, to: string) => {
    if (state.phase === 'pending' || to === from) return;
    wanted.current = `menu ${item}`;
    dispatch({ type: 'lift', item, from });
    dispatch({ type: 'drop', target: to });
    send(item, to);
  };
  return { state, message, lift, over, drop, cancel, dismiss, move, control, options };
}

type Translate = (key: string, values?: Record<string, string | number>) => string;

/** The hub's refusal in words. */
export function refusalText(
  t: Translate,
  reason: string,
  conditions: readonly string[],
  task: string,
  target: string,
): string {
  const named = conditions.map((code) =>
    ['assignee_required', 'resolution_required', 'children_done'].includes(code)
      ? t(`work.condition.${code}`)
      : t('work.condition.other'),
  );
  return t(`work.dnd.refused.${reason}`, {
    task,
    target,
    conditions: named.length > 0 ? named.join(', ') : t('work.condition.other'),
  });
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

/** "Move to …": the same move as a drag, by a list of the targets (module comment). */
export function MoveMenu({
  drag,
  item,
  from,
  testId = 'work.dnd.menu',
}: {
  readonly drag: DragDrop;
  readonly item: string;
  readonly from: string;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const menuId = useId();
  const button = useRef<HTMLButtonElement | null>(null);
  const menu = useRef<HTMLUListElement>(null);
  const choices = drag.options.targets.filter((target) => target !== from);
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
  const close = (focus: boolean) => {
    setOpen(false);
    if (focus) button.current?.focus();
  };
  useEffect(() => {
    if (open) menu.current?.querySelector<HTMLButtonElement>('button')?.focus();
  }, [open]);
  const onMenuKey = (event: KeyboardEvent<HTMLUListElement>) => {
    const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button')];
    const at = items.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === 'Escape') {
      event.preventDefault();
      close(true);
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      items[(at + step + items.length) % items.length]?.focus();
    }
  };
  return (
    <span className="relative inline-flex">
      <button
        ref={attach}
        type="button"
        className="min-h-11 rounded px-2 text-sm text-theme-accent-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus disabled:opacity-50 aria-disabled:opacity-50"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={t('work.dnd.menu.label', { task: drag.options.itemName(item) })}
        // while a move waits the button stays focusable (a disabled control would drop the focus) and opens nothing
        aria-disabled={busy || undefined}
        disabled={choices.length === 0}
        onClick={() => {
          if (!busy) setOpen((was) => !was);
        }}
        data-testid={testId}
      >
        {t('work.dnd.menu')}
      </button>
      {open && (
        <ul
          ref={menu}
          id={menuId}
          role="menu"
          aria-label={t('work.dnd.menu.list', { task: drag.options.itemName(item) })}
          className="absolute left-0 top-full z-40 mt-1 flex min-w-[12rem] flex-col rounded-lg border border-theme-border bg-theme-surface py-1 shadow-lg"
          onKeyDown={onMenuKey}
          onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) close(false);
          }}
          data-testid={`${testId}.list`}
        >
          {choices.map((target) => (
            <li key={target} role="none">
              <button
                type="button"
                role="menuitem"
                className="flex min-h-11 w-full items-center px-3 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:bg-theme-accent-surface focus-visible:outline-none"
                onClick={() => {
                  close(true);
                  drag.move(item, from, target);
                }}
                data-testid={`${testId}.item`}
                data-target={target}
              >
                {drag.options.targetName(target)}
              </button>
            </li>
          ))}
        </ul>
      )}
    </span>
  );
}

/** The live region of a place: it says each step of a move, the hub's answer and a refusal. */
export function Announcer({ drag, testId = 'work.dnd.live' }: { readonly drag: DragDrop; readonly testId?: string }) {
  return (
    <span className="sr-only" aria-live="polite" role="status" data-testid={testId}>
      {drag.message}
    </span>
  );
}

/** The mark of an item whose move waits for the hub. */
export function PendingMark({ testId = 'work.dnd.pending' }: { readonly testId?: string }) {
  const { t } = useI18n();
  return (
    <span
      className="inline-flex items-center gap-1 rounded border border-dashed border-theme-accent-border-strong px-1.5 text-xs font-medium text-theme-accent-text"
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
  const { t } = useI18n();
  const box = useRef<HTMLDivElement>(null);
  const shown = drag.state.phase === 'refused' ? `${drag.state.item} ${drag.state.to} ${drag.state.reason}` : '';
  useEffect(() => {
    if (shown !== '') showAboveBottomNav(box.current);
  }, [shown]);
  if (drag.state.phase !== 'refused') return null;
  const { item, to, reason, conditions } = drag.state;
  const { itemName, targetName } = drag.options;
  // shown, not announced: the place's live region (`Announcer`) says the refusal once
  return (
    <div
      ref={box}
      className="flex flex-wrap items-center gap-2 rounded border border-theme-danger-border bg-theme-danger-surface px-3 py-2 text-sm text-theme-danger-text"
      data-testid={testId}
      data-reason={reason}
      data-item={item}
    >
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
        {refusalText(t, reason, conditions, itemName(item), targetName(to))}
      </span>
      <button
        type="button"
        className="min-h-11 rounded px-2 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus"
        onClick={drag.dismiss}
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
