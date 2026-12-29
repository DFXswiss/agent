// The confirmation dialog of every membership change (06-web.md sections 7.1-7.3): an explanation, optional inputs,
// then the change with one line "Saving …" while it runs (plus "Attempt 2 of 3" after `seq_conflict`; key handling
// stays out of sight, ADR-058 section 4), and its error code with "Try again" if it is refused. Exported for the
// device screen (WEB-07: unassign and unpair) and the retirement of a device on the platform overview (ADR-1006, with
// sentences of its own for its refusals, `errorText`).
import '../../../core/i18n/lazy/members';
import { type ReactNode, useState } from 'react';
import { actionErrorCode, BATCH_ATTEMPTS, type SubmitProgress } from '../../../core/org/batch';
import { FORM_LABEL } from '../../calm/Card';
import { useI18n } from '../../i18n';
import { DialogActions } from '../../responsive/Sheet';
import { Dialog } from './Dialog';

export const BUTTON = 'min-h-11 rounded border border-gray-300 px-4';
export const PRIMARY = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50';
export const DANGER = 'min-h-11 rounded bg-red-800 px-4 text-white disabled:opacity-50';
/** A field of a dialog's form (the design's field: radius 10, at most 560 px wide). */
export const FIELD = 'min-h-11 w-full min-w-0 max-w-[560px] rounded-[10px] border border-gray-300 px-3 text-sm';
/** The label of a field, above it: the design's field label (12 px, the secondary text colour), as `FORM_LABEL`. */
export const LABEL = FORM_LABEL;
/** A square icon button of a page head ("+"): 44 px below `md`, 40 px from `md`. */
export const ICON_BUTTON =
  'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded border border-gray-300 text-gray-900 ' +
  'hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:h-10 md:w-10';

/** The "+" of a page head's action that adds a thing. */
export function PlusIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M5 12h14M12 5v14" />
    </svg>
  );
}

/** What the progress view shows: the number of the current attempt. */
export interface ProgressView {
  readonly attempt: number;
}

export const NO_PROGRESS: ProgressView = { attempt: 1 };

/** The view after one progress report. */
export function advance(step: SubmitProgress): ProgressView {
  return { attempt: step.attempt };
}

export function Progress({ view, testId }: { readonly view: ProgressView; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <ul className="flex flex-col gap-1 text-sm" aria-live="polite" data-testid={`${testId}.progress`}>
      {view.attempt > 1 && (
        <li data-testid={`${testId}.progress.attempt`}>
          {t('members.progress.attempt', { attempt: view.attempt, max: BATCH_ATTEMPTS })}
        </li>
      )}
      <li data-testid={`${testId}.progress.save`}>{t('members.progress.save')}</li>
    </ul>
  );
}

export interface ActionDialogProps<T> {
  readonly title: string;
  /** The (i) of the title (`SheetProps.info`). */
  readonly info?: ReactNode;
  /** `data-testid` prefix: `<testId>` (dialog), `.confirm`, `.cancel`, `.progress`, `.error`. */
  readonly testId: string;
  readonly confirmLabel: string;
  readonly danger?: boolean;
  /** Inputs complete (the confirm button is enabled). */
  readonly ready?: boolean;
  readonly children?: ReactNode;
  /** Runs the change and reports progress; resolves when it was accepted, with what `onDone` is to have of it. */
  readonly run: (progress: (step: SubmitProgress) => void) => Promise<T>;
  /** Takes what `run` resolved to: this is the callback of the click, so a state `run` sets is not in it yet. */
  readonly onDone: (made: T) => void;
  readonly onClose: () => void;
  /** What a refusal says when the caller has sentences of its own (a code outside the error catalog, e.g. a reason of
   *  `detail`); default: the title of the error catalog. */
  readonly errorText?: (code: string) => ReactNode;
}

export function ActionDialog<T>(props: ActionDialogProps<T>) {
  const { title, testId, confirmLabel, danger = false, ready = true, children, run, onDone, onClose } = props;
  const { errorText, info } = props;
  const { t, error } = useI18n();
  const [view, setView] = useState<ProgressView | null>(null);
  const [code, setCode] = useState<string | null>(null);
  const confirm = async () => {
    setCode(null);
    setView(NO_PROGRESS);
    let made: T;
    try {
      made = await run((step) => setView(advance(step)));
    } catch (failure) {
      setView(null);
      setCode(actionErrorCode(failure));
      return;
    }
    onDone(made);
  };
  const busy = view !== null;
  return (
    <Dialog title={title} info={info} testId={testId} busy={busy} onClose={onClose}>
      {children}
      {busy && <Progress view={view} testId={testId} />}
      {code !== null && errorText === undefined && (
        <p role="alert" className="text-red-800" data-testid={`${testId}.error`} data-code={code}>
          {error(code).title}
        </p>
      )}
      {code !== null && errorText !== undefined && (
        <div
          role="alert"
          className="flex min-w-0 flex-wrap items-center gap-x-4 text-red-800"
          data-testid={`${testId}.error`}
          data-code={code}
        >
          {errorText(code)}
        </div>
      )}
      <DialogActions>
        <button type="button" className={BUTTON} disabled={busy} onClick={onClose} data-testid={`${testId}.cancel`}>
          {t('members.cancel')}
        </button>
        <button
          type="button"
          className={danger ? DANGER : PRIMARY}
          disabled={busy || !ready}
          onClick={() => void confirm()}
          data-testid={`${testId}.confirm`}
        >
          {confirmLabel}
        </button>
      </DialogActions>
    </Dialog>
  );
}
