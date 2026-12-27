// The one dialog of the web client (06-web.md sections 12.1, 12.3 and 12.3a, "Dialogs"), as the prototype's `<dialog>`:
// up to 560 px wide a sheet that rises from the lower edge, as wide as the screen, at most 85 % of its height, radius 12
// at its upper corners and no line below; wider a centred card (at most 560 px wide, radius 12, a 1 px line, no
// shadow). Its head holds only the title (and its (i), `info`), with a line below it; head and body have an inset of 24 px (16 px below
// `md`). The body's actions are `DialogActions`: Cancel first, then the primary action, left-aligned; there is no Close
// link. Labelled by its title, keyboard operable, focus trapped inside while open, Escape closes it unless it is busy;
// focus moves to the first field (else the first control) on open and back to the opener on close.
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
  /** The (i) of the title (`Info`): what the whole dialog is about, beside the heading and outside its name. */
  readonly info?: ReactNode;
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

/** The backdrop and the box of the dialog (module comment): the phone's bottom sheet up to 560 px, the centred card
 *  wider. */
const BACKDROP = 'items-end min-[561px]:items-center min-[561px]:p-4';
const BOX =
  'max-h-[85dvh] rounded-t-lg border border-b-0 border-gray-200 min-[561px]:max-h-[calc(100dvh-48px)] ' +
  'min-[561px]:max-w-[560px] min-[561px]:rounded-lg min-[561px]:border-b';

export function Sheet({ title, info, testId, busy = false, onClose, dismiss, dismissTestId, children }: SheetProps) {
  const titleId = useId();
  const box = useRef<HTMLDivElement>(null);
  useInitialFocus(box);
  return (
    <div className={`fixed inset-0 z-40 flex justify-center bg-black/40 ${BACKDROP}`}>
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={`flex w-full flex-col overflow-y-auto bg-white [overflow-wrap:anywhere] ${BOX}`}
        onKeyDown={(event) => trapKey(event, box.current!, () => (busy ? undefined : onClose()))}
        data-testid={testId}
      >
        <div
          className="flex flex-wrap items-center gap-x-1 border-b border-gray-200 p-4 md:p-6"
          data-testid={`${testId}.head`}
        >
          <h2 id={titleId} className="min-w-0 text-lg font-semibold">
            {title}
          </h2>
          {info}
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
