// The text composer shared by the community (14-community.md section 6) and a conversation of direct messages
// (ADR-1050): a textarea, Enter sends, Shift+Enter breaks the line, a send button (phones), a character counter near
// the limit. The text is cleaned like a community text (`cleanText`) and handed to `onSend`; a refused send keeps the
// text and shows the refusal - `429` with the wait time, everything else from the error catalog. What was typed while
// the text was sent stays. The caller adds what is its own above the field (`children`: the community's name, the
// message a reply answers) and names its own texts (label, placeholder, the button while sending) and the test IDs
// (`testId`, `.text`, `.send`, `.counter`, `.error`); the texts every composer shares are the start catalog's `chat`.
import { type KeyboardEvent, type ReactNode, useId, useRef, useState } from 'react';
import { cleanText } from '../../core/crypto/community';
import { HubError } from '../../core/net/signedFetch';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAboveKeyboard } from '../responsive/keyboard';
import { useAppEnv } from '../shell/context';

/** The counter appears when at most this share of the limit is left. */
export const NEAR_LIMIT = 0.1;

/** The message keys of the texts that are a caller's own; everything identical in every composer (the button, the
 *  hint, the counter, the rate limit) is the shared area `chat` of the start catalog. */
export interface ComposerTexts {
  readonly label: string;
  readonly placeholder: string;
  /** The button while a send runs; without it the button keeps `chat.send`. */
  readonly sending?: string;
}

export interface TextComposerProps {
  /** Sends the cleaned text; a rejection is shown and keeps the text. */
  readonly onSend: (text: string) => Promise<void>;
  /** The most characters of the cleaned text. */
  readonly limit: number;
  /** The error code of a rejection of `onSend` (the error catalog's key). */
  readonly codeOf: (failure: unknown) => string;
  readonly texts: ComposerTexts;
  /** Parameters of the label (a conversation names the other person). */
  readonly labelParams?: Readonly<Record<string, string>>;
  /** False while the caller has something else that is not ready to send (the community's name). */
  readonly ready?: boolean;
  readonly testId: string;
  readonly children?: ReactNode;
}

type Status =
  | { readonly kind: 'idle' }
  | { readonly kind: 'sending' }
  | { readonly kind: 'error'; readonly code: string; readonly retryAfter: number | null };

const length = (text: string): number => [...text].length;

export function TextComposer(props: TextComposerProps) {
  const { onSend, limit, codeOf, texts, labelParams, ready = true, testId, children } = props;
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const online = useStore((state) => state.connection.online, app.store);
  const [text, setText] = useState('');
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const form = useRef<HTMLFormElement>(null);
  useAboveKeyboard(form);
  const fieldId = useId();
  const cleaned = cleanText(text);
  const left = limit - length(cleaned);
  const sending = status.kind === 'sending';
  const disabled = sending || !online || !ready || cleaned === '' || left < 0;

  const send = async () => {
    if (disabled) return;
    setStatus({ kind: 'sending' });
    const sent = text;
    try {
      await onSend(cleaned);
      // what was typed while the text was sent stays
      setText((current) => (current === sent ? '' : current));
      setStatus({ kind: 'idle' });
    } catch (failure) {
      const retryAfter = failure instanceof HubError ? failure.retryAfter : null;
      setStatus({ kind: 'error', code: codeOf(failure), retryAfter });
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  };

  const label = !online ? 'chat.offline' : sending && texts.sending !== undefined ? texts.sending : 'chat.send';
  return (
    <form
      ref={form}
      className="flex flex-col gap-2 border-t border-gray-200 pt-4"
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
      data-testid={testId}
    >
      {children}
      <label htmlFor={fieldId} className="sr-only">
        {t(texts.label, labelParams)}
      </label>
      {/* the design's composer: the field and its bar in one box with radius 10, the hint at the left of the bar and
          "Send" at its right */}
      <div className="flex min-w-0 flex-col rounded-[10px] border border-gray-200 bg-white focus-within:border-blue-700">
        <textarea
          id={fieldId}
          className="block min-h-20 w-full resize-y rounded-t-[10px] border-0 bg-transparent px-4 py-2 text-sm leading-6 outline-none focus:outline-none md:min-h-[120px]"
          placeholder={t(texts.placeholder)}
          value={text}
          rows={3}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={onKeyDown}
          aria-describedby={`${fieldId}-hint`}
          data-testid={`${testId}.text`}
        />
        <div className="flex min-w-0 flex-wrap items-center gap-2 border-t border-gray-100 py-2 pl-4 pr-2">
          <span id={`${fieldId}-hint`} className="min-w-0 text-xs text-gray-500 max-md:sr-only">
            {t('chat.hint')}
          </span>
          {left <= limit * NEAR_LIMIT && (
            <span
              className={`font-mono text-xs ${left < 0 ? 'font-semibold text-red-800' : 'text-gray-500'}`}
              aria-live="polite"
              data-testid={`${testId}.counter`}
            >
              {left < 0 ? t('chat.over', { count: -left }) : t('chat.left', { count: left })}
            </span>
          )}
          <button
            type="submit"
            className="ml-auto inline-flex min-h-11 items-center justify-center rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-50 md:min-h-9"
            disabled={disabled}
            data-testid={`${testId}.send`}
          >
            {t(label)}
          </button>
        </div>
      </div>
      {status.kind === 'error' && (
        <div
          role="alert"
          className="flex flex-col gap-1 text-sm text-red-800"
          data-testid={`${testId}.error`}
          data-code={status.code}
        >
          {status.code === 'rate_limited' ? (
            <p>
              {status.retryAfter === null
                ? t('chat.rate.short')
                : t('chat.rate', { seconds: Math.max(1, status.retryAfter) })}
            </p>
          ) : (
            <>
              <p className="font-semibold">{error(status.code).title}</p>
              <p>{error(status.code).body}</p>
            </>
          )}
        </div>
      )}
    </form>
  );
}
