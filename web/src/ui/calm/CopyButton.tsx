// The shared control that copies a text to the clipboard (rule "use what already exists": until ADR-796 a button of
// the device screens, a second one in the account settings and a third one in `NameWithId`). Four screens ADR-796
// does not convert still copy with code of their own, and the work package of each moves it here
// (docs/platform/calm-pages-work-packages.md): `screens/members/InviteSection.tsx` (WP-3),
// `settings/sections/passkeys/AccountCode.tsx` and `settings/sections/github/ConnectFlow.tsx` (WP-5),
// `screens/invite/RecoveryCodeStep.tsx` (WP-7). Two looks of the same job:
//
// - a button with its label, which may turn into `copiedLabel` once the clipboard took the text (an enrolment code, a
//   command, an invitation link, the user ID);
// - `icon`: a compact icon with a full touch target, named for screen readers by `label` (the copy control of an ID
//   beside a name, `NameWithId`).
//
// What happened is said where the caller wants it: `status` shows "copied" or "could not be copied" beside the
// control in a polite live region, `onResult` hands the outcome to a caller that says it elsewhere on its page.
// With `resetMs` the control returns to its first state after that time.
import { useEffect, useState } from 'react';

export type CopyState = 'idle' | 'copied' | 'failed';

const clipboardWrite = (text: string) => navigator.clipboard.writeText(text);

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4';
// a full touch target (44 × 44) around an icon of the size of the text: the negative margin keeps the line as high as
// the text
const ICON =
  '-my-3 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-gray-600 hover:text-blue-800 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

export interface CopyButtonProps {
  /** The text the control copies. */
  readonly text: string;
  /** The label of the button; of the icon its accessible name. */
  readonly label: string;
  /** The label once the clipboard took the text (the button only; default: the label stays). */
  readonly copiedLabel?: string;
  /** The compact icon instead of the labelled button. */
  readonly icon?: boolean;
  /** The tooltip of the control. */
  readonly title?: string;
  /** The accessible name of the labelled button where its label alone does not say it (a short ID, `ShortId`). */
  readonly spoken?: string;
  /** The texts of the outcome, shown beside the control in a polite live region (`<testId>.status`). */
  readonly status?: { readonly copied: string; readonly failed: string };
  /** Called with the outcome of every copy. */
  readonly onResult?: (state: 'copied' | 'failed') => void;
  /** Back to the first state after this many milliseconds (default: the outcome stays). */
  readonly resetMs?: number;
  /** Writes text to the clipboard (default `navigator.clipboard.writeText`). */
  readonly copy?: (text: string) => Promise<void>;
  /** The classes of the labelled button, where a page has its own (default: the bordered button). */
  readonly className?: string;
  readonly testId: string;
}

export function CopyButton(props: CopyButtonProps) {
  const { text, label, icon = false, status, onResult, resetMs, copy = clipboardWrite, testId } = props;
  const [state, setState] = useState<CopyState>('idle');
  useEffect(() => {
    if (state === 'idle' || resetMs === undefined) return;
    const timer = setTimeout(() => setState('idle'), resetMs);
    return () => clearTimeout(timer);
  }, [state, resetMs]);
  const done = (next: 'copied' | 'failed') => {
    setState(next);
    onResult?.(next);
  };
  const write = () =>
    // a browser without a clipboard throws before any promise exists
    Promise.resolve()
      .then(() => copy(text))
      .then(
        () => done('copied'),
        () => done('failed'),
      );
  return (
    <>
      <button
        type="button"
        {...(icon ? { 'aria-label': label } : props.spoken !== undefined && { 'aria-label': props.spoken })}
        {...(props.title !== undefined && { title: props.title })}
        className={icon ? ICON : (props.className ?? BUTTON)}
        onClick={() => void write()}
        data-testid={testId}
        data-copy={state}
      >
        {icon ? (
          <svg viewBox="0 0 20 20" className="h-4 w-4" aria-hidden="true" focusable="false">
            {state === 'copied' ? (
              <path
                d="M4 10.5l4 4 8-9"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ) : (
              <>
                <rect x="7" y="7" width="9.5" height="9.5" rx="2" fill="none" stroke="currentColor" strokeWidth="1.5" />
                <path
                  d="M13 4.5V4a1.5 1.5 0 0 0-1.5-1.5H5A1.5 1.5 0 0 0 3.5 4v6.5A1.5 1.5 0 0 0 5 12h.5"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                />
              </>
            )}
          </svg>
        ) : state === 'copied' && props.copiedLabel !== undefined ? (
          props.copiedLabel
        ) : (
          label
        )}
      </button>
      {status !== undefined && (
        <span
          role="status"
          className={`min-w-0 text-xs ${state === 'failed' ? 'text-red-800' : 'text-green-800'}`}
          data-testid={`${testId}.status`}
        >
          {state === 'copied' && status.copied}
          {state === 'failed' && status.failed}
        </span>
      )}
    </>
  );
}
