// The one dialog of the web client (06-web.md sections 12.1, 12.3 and 12.3a, "Dialogs"): a full-screen sheet below
// `md` and a centred card from `md` (at most 560 px wide, radius 12, a 1 px line, no shadow). Its head holds only the
// title, with a line below it; head and body have an inset of 24 px (16 px below `md`). The body's actions are
// `DialogActions`: Cancel first, then the primary action, left-aligned; there is no Close link. Labelled by its title,
// keyboard operable, focus trapped inside while open, Escape closes it unless it is busy; focus moves to the first
// control on open and back to the opener on close.
//
// A dialog that only shows something (an explanation, details, a read-only list) is the same sheet with `dismiss`: its
// body, then the dialog's actions with the one button that closes it (the design's read-only dialog, which has no
// primary action).
import { type ReactNode, useId, useRef } from 'react';
import { trapKey, useInitialFocus } from '../a11y/focus';

/** The quiet button of a dialog's actions (Cancel, the close button of a read-only dialog). */
export const DIALOG_BUTTON =
  'min-h-11 rounded border border-gray-300 px-4 text-sm font-semibold text-gray-900 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

export interface SheetProps {
  readonly title: string;
  readonly testId: string;
  /** Closing (Escape) is ignored while busy. */
  readonly busy?: boolean;
  readonly onClose: () => void;
  /** A read-only dialog: the label of the one button at its end that closes it (`<testId>.dismiss`). */
  readonly dismiss?: string;
  /** The test id of that button, where a caller keeps its own (default `<testId>.dismiss`). */
  readonly dismissTestId?: string;
  readonly children: ReactNode;
}

export function Sheet({ title, testId, busy = false, onClose, dismiss, dismissTestId, children }: SheetProps) {
  const titleId = useId();
  const box = useRef<HTMLDivElement>(null);
  useInitialFocus(box);
  return (
    <div className="fixed inset-0 z-40 flex items-stretch justify-center bg-black/40 md:items-center md:p-4">
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="flex h-full w-full flex-col overflow-y-auto bg-white [overflow-wrap:anywhere] md:h-auto md:max-h-[calc(100dvh-48px)] md:max-w-[560px] md:rounded-lg md:border md:border-gray-200"
        onKeyDown={(event) => trapKey(event, box.current!, () => (busy ? undefined : onClose()))}
        data-testid={testId}
      >
        <div className="border-b border-gray-200 p-4 md:p-6" data-testid={`${testId}.head`}>
          <h2 id={titleId} className="text-lg font-semibold">
            {title}
          </h2>
        </div>
        <div className="flex flex-col gap-6 p-4 pb-[calc(1rem+env(safe-area-inset-bottom))] md:p-6">
          {children}
          {dismiss !== undefined && (
            <DialogActions>
              <button
                type="button"
                className={DIALOG_BUTTON}
                onClick={() => {
                  if (!busy) onClose();
                }}
                data-testid={dismissTestId ?? `${testId}.dismiss`}
              >
                {dismiss}
              </button>
            </DialogActions>
          )}
        </div>
      </div>
    </div>
  );
}

/** The actions at the end of a dialog: Cancel first, then the primary action, left-aligned (the design's one order). */
export function DialogActions({ children, testId }: { readonly children: ReactNode; readonly testId?: string }) {
  return (
    <div className="flex flex-wrap items-center justify-start gap-2" data-testid={testId}>
      {children}
    </div>
  );
}
