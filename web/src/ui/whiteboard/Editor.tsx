// The editor of an entry (06-web.md section 6.1): a labelled Markdown text area; for a new entry the optional
// checkbox "Notify participants" (`notify:true`, 03-api.md section 4.9). The new entry is the board's inline form of the
// DFX Work design ("New entry", no Cancel); an entry being edited has Cancel. Save is possible with 1–65 536 characters;
// a failure shows the catalog message and keeps the text (a retry re-sends the same sealed event).
// A task that is a running review of a release takes no entry; the hub's refusal says so in a sentence of its own.
import { useId, useState } from 'react';
import { isReviewRunning, sendErrorCode } from '../../core/tasks/send';
import { validText } from '../../core/whiteboards/project';
import { useI18n } from '../i18n';
import { BUTTON, PRIMARY } from '../screens/task/look';

export interface EditorProps {
  readonly initial: string;
  /** Show the notify checkbox (new entries only). */
  readonly withNotify: boolean;
  readonly onSave: (text: string, notify: boolean) => Promise<void>;
  /** Without it there is no Cancel (the board's inline "New entry"). */
  readonly onCancel?: () => void;
  /** The field's label (default "Entry (Markdown)") and its test id. */
  readonly label?: string;
  readonly labelTestId?: string;
}

export function Editor({ initial, withNotify, onSave, onCancel, label, labelTestId }: EditorProps) {
  const { t, error } = useI18n();
  const textId = useId();
  const [text, setText] = useState(initial);
  const [notify, setNotify] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<{ readonly code: string; readonly review: boolean } | null>(null);
  const save = async () => {
    setBusy(true);
    setFailed(null);
    try {
      await onSave(text, notify);
    } catch (failure) {
      setFailed({ code: sendErrorCode(failure), review: isReviewRunning(failure) });
      setBusy(false);
    }
  };
  return (
    <form
      // the design's entry field: at most 560 px wide
      className="flex w-full max-w-[560px] flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="whiteboard.editor"
    >
      <label htmlFor={textId} className="text-xs text-gray-500" data-testid={labelTestId}>
        {label ?? t('whiteboard.editor.label')}
      </label>
      <textarea
        id={textId}
        rows={3}
        className="min-h-24 rounded-[10px] border border-gray-300 bg-white p-2 text-sm"
        value={text}
        onChange={(event) => setText(event.target.value)}
        data-testid="whiteboard.editor.text"
      />
      {withNotify && (
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input
            type="checkbox"
            className="h-5 w-5"
            checked={notify}
            onChange={(event) => setNotify(event.target.checked)}
            data-testid="whiteboard.editor.notify"
          />
          {t('whiteboard.editor.notify')}
        </label>
      )}
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="whiteboard.editor.error" data-code={failed.code}>
          {failed.review
            ? t('task.review_running')
            : t('whiteboard.editor.failed', { reason: error(failed.code).title })}
        </p>
      )}
      <div className="flex gap-2">
        <button
          type="submit"
          className={PRIMARY}
          disabled={busy || !validText(text)}
          data-testid="whiteboard.editor.save"
        >
          {busy ? t('whiteboard.editor.saving') : t('whiteboard.editor.save')}
        </button>
        {onCancel !== undefined && (
          <button type="button" className={BUTTON} onClick={onCancel} data-testid="whiteboard.editor.cancel">
            {t('whiteboard.cancel')}
          </button>
        )}
      </div>
    </form>
  );
}
