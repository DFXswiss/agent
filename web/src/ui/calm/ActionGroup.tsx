// The actions of a row or a card (ADR-796: a destructive action never stands side by side with a harmless one). One
// primary action is a button; every further harmless action stands in a quiet menu ("More actions"), and the
// destructive ones (remove, sign out, revoke) close that menu as a group of their own, below a divider and in red. The
// menu is a keyboard menu: the arrow keys, Home and End move, Escape closes it and returns to its button, and it
// closes when the focus leaves it. The block only calls `onSelect`; a confirmation stays with the caller.
import '../../core/i18n/lazy/calm';
import { type KeyboardEvent, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import { PRIMARY } from '../screens/members/ActionDialog';

export interface Action {
  /** The qualifier of the action (`data-action`). */
  readonly id: string;
  readonly label: string;
  readonly onSelect: () => void;
  readonly disabled?: boolean;
  /** What the action does, as the entry's `title` (its description for a screen reader too). */
  readonly title?: string;
  /** The test id of the action's button (default `<testId>.primary` or `<testId>.item`): a page that moved its
   *  buttons into the group keeps the hooks they had. */
  readonly testId?: string;
}

export interface ActionGroupProps {
  readonly primary?: Action;
  /** Further harmless actions, in the menu. */
  readonly more?: readonly Action[];
  /** Destructive actions: the last group of the menu, below a divider, in red. */
  readonly destructive?: readonly Action[];
  /** The accessible name of the menu button (default "More actions"; name the thing when a page has several). */
  readonly label?: string;
  /** Prefix of the test ids: `<testId>.primary`, `.more`, `.menu`, `.item`, `.destructive`. */
  readonly testId?: string;
  /** `row`: the menu button of a table row (`RowMenu`): three dots without a frame, 32 px from `md`, 44 px below. */
  readonly look?: 'bordered' | 'row';
  /** Opt-in: the menu opens above its button where below it would be covered and above it has room (`opensUp`).
   *  Without it the menu always opens below, as it did before (the rows of WM-19a and of the pull requests opt in). */
  readonly flipUp?: boolean;
  /** Opt-in: the menu opens from the start of its group where from its end it would leave the viewport on the left
   *  and from the start it fits (`opensStart`): a group at the left edge of a phone's page head (WM-15a's rule). */
  readonly flipStart?: boolean;
}

/** An entry of the menu (the design's menu, 06-web.md section 12.3a): 44 px high, radius 8, a quiet tint on hover. */
const ITEM =
  'min-h-11 w-full rounded px-4 text-left text-sm font-medium hover:bg-gray-100 focus-visible:bg-gray-100 ' +
  'focus-visible:outline-none disabled:text-gray-500';
const MORE: Readonly<Record<'bordered' | 'row', string>> = {
  bordered:
    'inline-flex h-11 w-11 items-center justify-center rounded border border-gray-300 bg-white text-gray-700 ' +
    'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700',
  row:
    'inline-flex h-11 w-11 items-center justify-center rounded text-gray-600 hover:bg-gray-100 md:h-8 md:w-8 ' +
    'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700',
};
const KEYS: Readonly<Record<string, (index: number, count: number) => number>> = {
  ArrowDown: (index, count) => (index + 1) % count,
  ArrowUp: (index, count) => (index - 1 + count) % count,
  Home: () => 0,
  End: (_index, count) => count - 1,
};

/** The menu below its button (the design's menu: radius 12, a 1 px line and no shadow, an inset of 8 px around its
 *  entries), and what an opted-in menu adds to open above it (`flipUp`) or from its group's start (`flipStart`). */
const MENU =
  'absolute right-0 top-full z-20 mt-2 flex w-max min-w-[220px] max-w-[calc(100vw-2rem)] flex-col rounded-lg ' +
  'border border-gray-200 bg-white p-2';
const MENU_UP = 'data-[up=true]:bottom-full data-[up=true]:top-auto data-[up=true]:mb-2 data-[up=true]:mt-0';
const MENU_START = 'data-[start=true]:left-0 data-[start=true]:right-auto';

const NONE: readonly Action[] = [];
const USABLE = 'button:not([disabled])';

/** The gap between the button and a menu above it (`mb-2`), as below it (`mt-2`). */
export const MENU_GAP = 8;
const CLIPS = new Set(['auto', 'scroll', 'hidden', 'clip']);

/**
 * Whether a menu that opens below its button would end under the floor of the visible page - the phone's bottom
 * navigation where it is shown (`shell.bottom`), else the lower edge of the viewport, and the lower edge of the
 * nearest scroll frame that clips it (`frame`, `clippingFrame`) - while it fits above the button, the gap included,
 * below the ceiling (the viewport's top, and the frame's top): then it opens above, so none of its entries is covered
 * or clipped (a row near the end of a page on a short phone, where the page cannot scroll further).
 */
export function opensUp(
  menu: DOMRect,
  button: DOMRect,
  bar: Element | null,
  viewport: number,
  frame: DOMRect | null = null,
): boolean {
  const shown = bar !== null && bar.getClientRects().length > 0 ? bar.getBoundingClientRect().top : viewport;
  const floor = frame === null ? shown : Math.min(shown, frame.bottom);
  const ceiling = frame === null ? 0 : Math.max(0, frame.top);
  return menu.bottom > floor && button.top - MENU_GAP - menu.height >= ceiling;
}

/** Whether a menu at the end of its group would start left of the viewport while from the group's start it ends inside
 *  it: then it opens from the start, so none of its entries is cut off at the left edge. */
export function opensStart(menu: DOMRect, group: DOMRect, viewport: number): boolean {
  return menu.left < 0 && group.left + menu.width <= viewport;
}

/** The box of the nearest ancestor of `element` that clips its overflow vertically (a capped, scrolling table), null
 *  when only the viewport clips it. */
export function clippingFrame(element: Element): DOMRect | null {
  for (let node = element.parentElement; node !== null && node !== document.body; node = node.parentElement) {
    if (CLIPS.has(getComputedStyle(node).overflowY)) return node.getBoundingClientRect();
  }
  return null;
}

export function ActionGroup(props: ActionGroupProps) {
  const { primary, more = NONE, destructive = NONE, testId = 'calm.actions', look = 'bordered' } = props;
  const flipUp = props.flipUp === true;
  const flipStart = props.flipStart === true;
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();
  // only where opted in (`flipUp`), before the opened menu is painted: above its button where below it would be
  // covered and above it has room (`opensUp`), marked on the menu itself (`data-up`, which its classes read), so no
  // second render is needed
  useLayoutEffect(() => {
    // likewise only where opted in (`flipStart`): from the group's start where from its end it would leave the viewport
    if (!open || !flipStart) return;
    const box = menu.current!;
    box.dataset.start = String(
      opensStart(box.getBoundingClientRect(), root.current!.getBoundingClientRect(), window.innerWidth),
    );
  }, [open, flipStart]);
  useLayoutEffect(() => {
    if (!open || !flipUp) return;
    const bar = document.querySelector('[data-testid="shell.bottom"]');
    const box = menu.current!;
    const group = root.current!;
    const up = opensUp(
      box.getBoundingClientRect(),
      group.getBoundingClientRect(),
      bar,
      window.innerHeight,
      clippingFrame(group),
    );
    box.dataset.up = String(up);
  }, [open, flipUp]);
  // the opened menu takes the focus: its first action that can be used
  useEffect(() => {
    if (open) menu.current!.querySelector<HTMLElement>(USABLE)?.focus();
  }, [open]);
  const close = () => {
    setOpen(false);
    button.current!.focus();
  };
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
      return;
    }
    const step = KEYS[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const found = [...menu.current!.querySelectorAll<HTMLElement>(USABLE)];
    found[step(found.indexOf(document.activeElement as HTMLElement), found.length)]?.focus();
  };
  const entry = (action: Action, danger: boolean) => (
    <button
      key={action.id}
      type="button"
      role="menuitem"
      tabIndex={-1}
      disabled={action.disabled === true}
      className={danger ? `${ITEM} text-red-800` : `${ITEM} text-gray-900`}
      {...(action.title !== undefined && { title: action.title })}
      onClick={() => {
        close();
        action.onSelect();
      }}
      data-testid={action.testId ?? `${testId}.item`}
      data-action={action.id}
      data-destructive={String(danger)}
    >
      {action.label}
    </button>
  );
  return (
    <div
      ref={root}
      className="relative inline-flex shrink-0 items-center gap-2"
      // the focus left the group (Tab, a click elsewhere): the menu closes without taking the focus back
      onBlur={(event) => {
        if (!root.current!.contains(event.relatedTarget)) setOpen(false);
      }}
      data-testid={testId}
      {...(flipUp && { 'data-flips-up': 'true' })}
      {...(flipStart && { 'data-flips-start': 'true' })}
    >
      {primary !== undefined && (
        <button
          type="button"
          className={`${PRIMARY} whitespace-nowrap`}
          disabled={primary.disabled === true}
          onClick={() => {
            // an opened menu does not stay beside the action that was chosen
            setOpen(false);
            primary.onSelect();
          }}
          data-testid={primary.testId ?? `${testId}.primary`}
          data-action={primary.id}
        >
          {primary.label}
        </button>
      )}
      {more.length + destructive.length > 0 && (
        <button
          ref={button}
          type="button"
          aria-label={props.label ?? t('calm.actions.more')}
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={menuId}
          className={MORE[look]}
          onClick={() => setOpen(!open)}
          onKeyDown={(event) => {
            if (event.key !== 'ArrowDown') return;
            event.preventDefault();
            setOpen(true);
          }}
          data-testid={`${testId}.more`}
          data-look={look}
        >
          {look === 'row' ? (
            <svg viewBox="0 0 16 16" className="h-4 w-4" aria-hidden="true" focusable="false">
              <circle cx="8" cy="3.25" r="1.15" fill="currentColor" />
              <circle cx="8" cy="8" r="1.15" fill="currentColor" />
              <circle cx="8" cy="12.75" r="1.15" fill="currentColor" />
            </svg>
          ) : (
            <svg viewBox="0 0 20 20" className="h-5 w-5" aria-hidden="true" focusable="false">
              <circle cx="4" cy="10" r="1.6" fill="currentColor" />
              <circle cx="10" cy="10" r="1.6" fill="currentColor" />
              <circle cx="16" cy="10" r="1.6" fill="currentColor" />
            </svg>
          )}
        </button>
      )}
      {open && (
        <div
          ref={menu}
          id={menuId}
          role="menu"
          aria-label={props.label ?? t('calm.actions.more')}
          // the design's menu: radius 12, a 1 px line and no shadow, an inset of 8 px around its entries
          className={[MENU, ...(flipUp ? [MENU_UP] : []), ...(flipStart ? [MENU_START] : [])].join(' ')}
          onKeyDown={onKey}
          // a browser that does not focus a clicked button must not take the click for the focus leaving the menu
          onMouseDown={(event) => event.preventDefault()}
          data-testid={`${testId}.menu`}
        >
          {more.map((action) => entry(action, false))}
          {destructive.length > 0 && (
            <div
              role="group"
              className={more.length > 0 ? 'mt-2 flex flex-col border-t border-gray-200 pt-2' : 'flex flex-col'}
              data-testid={`${testId}.destructive`}
            >
              {destructive.map((action) => entry(action, true))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
