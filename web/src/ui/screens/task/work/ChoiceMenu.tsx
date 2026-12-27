// A field of the detail column that opens a list of choices (ADR-906 section 10; work package WM-08): the type of a
// task. A button names the field and its value; it opens the keyboard menu of the shared drag and drop (`KeyboardMenu` of
// `ui/work/DragDrop.tsx`, the one behaviour of every menu of choices): the choice the field holds has the focus when it
// opens, the arrow keys, Home and End move, Enter or Space chooses, Escape closes it and gives the focus back to the
// button, and it closes when the focus leaves it. Its job is a field's value, not a move of work: its choices are radio
// items with the one the field holds checked, and choosing that one writes nothing. The button stays focusable while a
// write waits and then opens nothing (a disabled control would drop the focus). A native select is not used: its arrow
// keys change the value - and so would write - on every step. More than ten choices: the first ten and a search.
import { type ReactNode, type RefObject, useId, useState } from 'react';
import { KeyboardMenu, useMenuSearch } from '../../../work/DragDrop';

export interface Choice {
  readonly id: string;
  readonly label: ReactNode;
  /** The words of the label, which the search of a menu with more than ten choices looks through. */
  readonly text: string;
  /** The choice the field holds now: marked, and choosing it changes nothing. */
  readonly current?: boolean;
}

const NONE: readonly Choice[] = [];
const textOf = (choice: Choice): string => choice.text;

export function ChoiceMenu({
  value,
  label,
  menuLabel,
  choices,
  busy,
  onChoose,
  buttonRef,
  testId,
}: {
  /** What the button shows: the field's value. */
  readonly value: ReactNode;
  /** The accessible name of the button (the field and its value). */
  readonly label: string;
  readonly menuLabel: string;
  /** The choices, or the words the menu says while there are none to choose (they are read, the read failed). */
  readonly choices: { readonly list: readonly Choice[] } | { readonly note: string };
  readonly busy: boolean;
  readonly onChoose: (id: string) => void;
  readonly buttonRef: RefObject<HTMLButtonElement>;
  readonly testId: string;
}) {
  const [open, setOpen] = useState(false);
  const menuId = useId();
  // the menu takes the focus again once the choices are read
  const count = 'list' in choices ? choices.list.length : -1;
  const { shown, search, clear } = useMenuSearch('list' in choices ? choices.list : NONE, textOf);
  const close = (focus: boolean) => {
    setOpen(false);
    clear();
    if (focus) buttonRef.current?.focus();
  };
  return (
    <span className="relative inline-flex min-w-0 max-w-full">
      <button
        ref={buttonRef}
        type="button"
        className="inline-flex min-h-11 min-w-0 max-w-full items-center gap-2 rounded border border-theme-border px-2 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-disabled:cursor-progress"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={label}
        aria-disabled={busy || undefined}
        onClick={() => {
          if (!busy) setOpen((was) => !was);
        }}
        data-testid={testId}
      >
        {value}
        <svg
          viewBox="0 0 16 16"
          className="h-4 w-4 shrink-0 text-theme-text-muted"
          aria-hidden="true"
          focusable="false"
        >
          <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      </button>
      {open && (
        <KeyboardMenu
          id={menuId}
          label={menuLabel}
          button={buttonRef}
          onClose={close}
          focusKey={String(count)}
          search={search}
          className="absolute left-0 top-full z-40 mt-1 flex max-h-80 min-w-[12rem] max-w-[calc(100vw-2rem)] flex-col overflow-y-auto rounded-lg border border-theme-border bg-theme-surface py-1 shadow-lg"
          testId={`${testId}.menu`}
        >
          {'list' in choices ? (
            shown.map((choice) => (
              <li key={choice.id} role="none">
                <button
                  type="button"
                  role="menuitemradio"
                  aria-checked={choice.current === true}
                  className="flex min-h-11 w-full items-center gap-2 px-4 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:bg-theme-accent-surface focus-visible:outline-none aria-checked:font-semibold"
                  onClick={() => {
                    close(true);
                    if (choice.current !== true) onChoose(choice.id);
                  }}
                  data-testid={`${testId}.choice`}
                  data-choice={choice.id}
                >
                  {choice.label}
                </button>
              </li>
            ))
          ) : (
            <li role="none" className="px-4 py-2 text-sm text-theme-text-muted" data-testid={`${testId}.note`}>
              {choices.note}
            </li>
          )}
        </KeyboardMenu>
      )}
    </span>
  );
}
