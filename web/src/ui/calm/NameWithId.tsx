// A name instead of an ID (ADR-796): the name is what the page shows; the ID is never on the page and is handed out
// only on demand, by the control "Copy ID" (an icon with a full touch target, named for screen readers with the name
// it belongs to). The confirmation "ID copied" – or that it could not be copied – stands beside it in a polite live
// region and goes again after a moment.
import '../../core/i18n/lazy/calm';
import { type ReactNode, useEffect, useState } from 'react';
import { useI18n } from '../i18n';

/** How long the confirmation stays. */
export const COPIED_MS = 3000;

const clipboardWrite = (text: string) => navigator.clipboard.writeText(text);

type Copy = 'idle' | 'copied' | 'failed';

export interface NameWithIdProps {
  /** The name as text: shown, and part of the control's accessible name. */
  readonly name: string;
  /** The ID the control copies. */
  readonly id: string;
  /** Shown instead of the plain name (a link to the thing, the name with a badge). */
  readonly children?: ReactNode;
  /** Writes text to the clipboard (default `navigator.clipboard.writeText`). */
  readonly copy?: (text: string) => Promise<void>;
  /** The test id of the block; the control is `calm.copy-id`, its confirmation `calm.copy-id.status`. */
  readonly testId?: string;
}

export function NameWithId({ name, id, children, copy = clipboardWrite, testId = 'calm.name' }: NameWithIdProps) {
  const { t } = useI18n();
  const [state, setState] = useState<Copy>('idle');
  useEffect(() => {
    if (state === 'idle') return;
    const timer = setTimeout(() => setState('idle'), COPIED_MS);
    return () => clearTimeout(timer);
  }, [state]);
  const write = () =>
    // a browser without a clipboard throws before any promise exists
    Promise.resolve()
      .then(() => copy(id))
      .then(
        () => setState('copied'),
        () => setState('failed'),
      );
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1" data-testid={testId}>
      <span className="min-w-0 break-words" data-testid={`${testId}.text`}>
        {children ?? name}
      </span>
      <button
        type="button"
        aria-label={t('calm.copy-id.named', { name })}
        title={t('calm.copy-id')}
        // a full touch target (44 × 44) around an icon of the size of the text: the negative margin keeps the line as
        // high as the text
        className="-my-3 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded text-gray-600 hover:text-blue-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
        onClick={() => void write()}
        data-testid="calm.copy-id"
        data-copy={state}
      >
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
      </button>
      <span
        role="status"
        className={`min-w-0 text-xs ${state === 'failed' ? 'text-red-800' : 'text-green-800'}`}
        data-testid="calm.copy-id.status"
      >
        {state === 'copied' && t('calm.copy-id.copied')}
        {state === 'failed' && t('calm.copy-id.failed')}
      </span>
    </span>
  );
}
