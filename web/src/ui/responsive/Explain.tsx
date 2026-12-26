// The (i) of a figure or a warning: a button with the icon (a full touch target) and, opened by a click or a tap, the
// responsive sheet (`Sheet`: a modal dialog, full screen on a phone, keyboard operable, focus back on the button when it
// closes) that says how the figure is computed, with its numbers. Used by "My subscriptions" (`subscriptions/Why.tsx`)
// and the capacity warning of the device list (`screens/devices/Capacity.tsx`); each passes its own texts, so
// neither page loads the other's catalog.
import { type ReactNode, useState } from 'react';
import { createPortal } from 'react-dom';
import { Sheet } from './Sheet';

/** The (i) button named `label` and, opened, its sheet titled `title` with `children`. The sheet is rendered into the
 *  document body: a dialog is not part of the markup of the line the button stands in (no line handles its clicks or
 *  keys). */
export function Explain({
  label,
  closeLabel,
  title,
  testId,
  shown,
  onOpenChange,
  children,
}: {
  /** The name of the button ("How “net 40% free” is computed"). */
  readonly label: string;
  /** The text of the sheet's close button. */
  readonly closeLabel: string;
  readonly title: string;
  readonly testId: string;
  /** Whether the sheet is open, for a caller that keeps the state itself; without it the (i) keeps it. */
  readonly shown?: boolean;
  /** Told when the sheet opens and closes (the caller may keep the button while its sheet is open). */
  readonly onOpenChange?: (open: boolean) => void;
  readonly children: ReactNode;
}) {
  const [own, setOwn] = useState(false);
  const open = shown ?? own;
  const setOpen = (next: boolean) => {
    setOwn(next);
    onOpenChange?.(next);
  };
  return (
    <>
      <button
        type="button"
        aria-label={label}
        aria-haspopup="dialog"
        // a full touch target (44 × 44) around an icon of the size of the text: the negative margin keeps the line as
        // high as the text
        className="-my-3 -mr-3 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-blue-800"
        onClick={() => setOpen(true)}
        data-testid={testId}
      >
        <svg viewBox="0 0 20 20" className="h-4 w-4" aria-hidden="true" focusable="false">
          <circle cx="10" cy="10" r="8.75" fill="none" stroke="currentColor" strokeWidth="1.5" />
          <circle cx="10" cy="6" r="1.25" fill="currentColor" />
          <path d="M10 9v6" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
        </svg>
      </button>
      {open &&
        createPortal(
          // a key of the sheet stays with it: React passes the events of a portal on to the button's ancestors, and a
          // dialog the (i) stands in would close on the same Escape
          <div className="contents" onKeyDown={(event) => event.stopPropagation()}>
            <Sheet
              title={title}
              testId={`${testId}.sheet`}
              onClose={() => setOpen(false)}
              dismiss={closeLabel}
              dismissTestId={`${testId}.close`}
            >
              <div className="flex flex-col gap-2 text-sm" data-testid={`${testId}.text`}>
                {children}
              </div>
            </Sheet>
          </div>,
          document.body,
        )}
    </>
  );
}
