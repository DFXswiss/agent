// The filter card of an overview behind a magnifier (06-web.md section 12.3a, "Filter card"): closed it takes no height
// at all; the icon button in the head of the page (`PageHead`, `filter`) opens it above the first block and closes it.
// `useFilterCard` holds the state, `FilterToggle` is the button, `FilterPanel` the place of the card:
// - opened by the button the search field takes the focus, closed by the button or by Escape the button gets it back;
// - a filter never works unseen: the card is open when the page opens with one of its filters set, and while it is
//   closed the button carries the number of the filters set, as a mark and in its name. Closing clears no filter.
// The open state is no part of the address: a link with a filter opens the card, one without shows the page calm.
import '../../core/i18n/lazy/calm';
import { type KeyboardEvent, type ReactNode, type RefObject, useId, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { useI18n } from '../i18n';
import { HEADER_ICON_BUTTON, ShellIcon } from '../shell/icons';

export interface FilterCardState {
  readonly open: boolean;
  /** How many filters of the card are set. */
  readonly active: number;
  /** The ID of the panel the button controls. */
  readonly panelId: string;
  readonly button: RefObject<HTMLButtonElement>;
  /** For the search field of the card, which takes the focus when the button opens it. */
  readonly field: RefObject<HTMLInputElement>;
  readonly toggle: () => void;
  readonly onKeyDown: (event: KeyboardEvent) => void;
}

/** The state of a filter card of which `active` filters are set. */
export function useFilterCard(active: number): FilterCardState {
  const [open, setOpen] = useState(active > 0);
  const panelId = useId();
  const button = useRef<HTMLButtonElement>(null);
  const field = useRef<HTMLInputElement>(null);
  const show = (next: boolean) => {
    // at once: the field must be there to take the focus, and a phone opens its keyboard only within the tap
    flushSync(() => setOpen(next));
    // a card whose search field does not take `field` opens all the same, and the button keeps the focus
    (next ? field : button).current?.focus();
  };
  return {
    open,
    active,
    panelId,
    button,
    field,
    toggle: () => show(!open),
    onKeyDown: (event) => {
      if (event.key !== 'Escape' || !open) return;
      // the browser would clear a search field on Escape: the card closes and its filters stay
      event.preventDefault();
      event.stopPropagation();
      show(false);
    },
  };
}

/** The magnifier in the head of the page: a 44 px target that never makes its line higher. Below `md`, where it may
 *  stand directly beside a tool, its ground is drawn 4 px inside the target. */
export function FilterToggle({ card, testId }: { readonly card: FilterCardState; readonly testId: string }) {
  const { t } = useI18n();
  const { open, active, panelId, button, toggle, onKeyDown } = card;
  const marked = !open && active > 0;
  const label = marked ? t('calm.filter.toggle.active', { count: active }) : t('calm.filter.toggle');
  return (
    <button
      ref={button}
      type="button"
      className={`${HEADER_ICON_BUTTON} -my-2 aria-expanded:bg-gray-100 aria-expanded:text-gray-900 max-md:bg-clip-content max-md:p-1`}
      aria-label={label}
      title={label}
      aria-expanded={open}
      aria-controls={panelId}
      onClick={toggle}
      onKeyDown={onKeyDown}
      data-testid={`${testId}.toggle`}
    >
      <ShellIcon id="search" />
      {marked && (
        <span
          className="absolute right-1 top-1 h-4 min-w-4 rounded-full bg-blue-700 px-1 text-center font-mono text-[11px] font-semibold leading-4 text-white"
          aria-hidden="true"
          data-testid={`${testId}.mark`}
        >
          {active}
        </span>
      )}
    </button>
  );
}

/** The place of the card: hidden and empty while closed, so the blocks of the page stand as without it. Escape closes it
 *  from each of its fields, a select among them: open choices take their own Escape first - the browser's list does not
 *  give the key to the page, the searched one (`PickerSelect`) stops it - so the next one is meant for the card. */
export function FilterPanel({
  card,
  children,
  testId,
}: {
  readonly card: FilterCardState;
  readonly children: ReactNode;
  readonly testId: string;
}) {
  return (
    <div
      id={card.panelId}
      hidden={!card.open}
      className="min-w-0"
      onKeyDown={card.onKeyDown}
      data-testid={`${testId}.panel`}
    >
      {card.open && children}
    </div>
  );
}
