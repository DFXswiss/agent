// "Capture task" (E-41, ADR-107 section 7) beside the composer of a workgroup's task list and on the task overview of
// the organization: a toggle that opens the ticket form (`TicketForm.tsx`) in its own card – on the overview with the
// workgroup to capture in (the writable ones, the default first; one workgroup stays visible and disabled) – and sends
// it with `POST /v1/tasks` without a prompt: no agent starts. The toggle stays while the card is open. The sealed
// request is kept while the input is unchanged, so "Capture task" after a lost answer repeats the same request (same
// task ID). After the capture the card closes, focus returns to the toggle, and a line links the new task.
import { type ReactNode, useId, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { sendErrorCode } from '../../../core/tasks/send';
import { type PreparedCapture, prepareCapture, sendCapture } from '../../../core/tasks/tickets';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { EMPTY_VALUES, TicketForm, type TicketValues } from './TicketForm';

interface Kept {
  readonly input: string;
  readonly prepared: PreparedCapture;
}

export interface CapturePieces {
  /** The toggle. Null when there is no writable workgroup. */
  readonly toggle: ReactNode;
  /** "Task captured." and the link. Null until a capture succeeds and until the card opens again. */
  readonly status: ReactNode;
  /** The open card. Null while it is closed, so the form is absent from the document. */
  readonly card: ReactNode;
}

export function CaptureForm({
  org,
  wgs,
  name,
  parts,
}: {
  readonly org: string;
  /** The workgroups the user may capture in (`wg:write`), the preselected one first. */
  readonly wgs: readonly string[];
  /** The name of a workgroup (shown when there is a choice). */
  readonly name: (wg: string) => string;
  /**
   * Where the toggle, the status line and the card go. The overview puts the toggle and the status in the page head
   * and the card under it. Without this, the three stack (the workgroup task list).
   */
  readonly parts?: (pieces: CapturePieces) => ReactNode;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const wgId = useId();
  const cardId = useId();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [values, setValues] = useState<TicketValues>(EMPTY_VALUES);
  const [chosen, setChosen] = useState('');
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const [kept, setKept] = useState<Kept | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const close = () => {
    setValues(EMPTY_VALUES);
    setChosen('');
    setCode(null);
    setOpen(false);
    toggleRef.current?.focus();
  };
  if (wgs.length === 0) return parts ? <>{parts({ toggle: null, status: null, card: null })}</> : null;
  const wg = wgs.includes(chosen) ? chosen : wgs[0]!;
  const submit = async () => {
    setBusy(true);
    setCode(null);
    const input = JSON.stringify([wg, values]);
    try {
      const prepared =
        kept?.input === input
          ? kept.prepared
          : await prepareCapture(app.tasks, {
              org,
              wg,
              meta: values,
              urgency: values.urgency,
              assigneeId: values.assignee === '' ? null : values.assignee,
              topicId: values.topic === '' ? null : values.topic,
            });
      setKept({ input, prepared });
      const row = await sendCapture(app.tasks, prepared);
      setKept(null);
      setDone(row.task_id);
      close();
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  const toggle = (
    <button
      ref={toggleRef}
      type="button"
      className="dw-btn dw-btn-ghost dw-capture-toggle"
      aria-expanded={open}
      aria-controls={cardId}
      onClick={() => {
        if (open) close();
        else {
          setOpen(true);
          setDone(null);
        }
      }}
      data-testid="tickets.capture.open"
    >
      {t('tickets.capture.open')}
    </button>
  );
  const status =
    done === null ? null : (
      <p className="dw-capture-status" role="status" data-testid="tickets.capture.done">
        <span>{t('tickets.capture.done')}</span>{' '}
        <Link
          className="dw-capture-show"
          to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(done)}`}
          data-testid="tickets.capture.show"
        >
          {t('tickets.capture.show')}
        </Link>
      </p>
    );
  const card = open ? (
    <form
      id={cardId}
      className="dw-card dw-capture-card"
      aria-labelledby={`${wgId}-heading`}
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      onKeyDown={(event) => {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        close();
      }}
      data-testid="tickets.capture"
    >
      <h2 id={`${wgId}-heading`}>{t('tickets.capture.heading')}</h2>
      <p className="dw-capture-intro">{t('tickets.capture.intro')}</p>
      <div className="dw-capture-grid">
        <label className="dw-filter-field" htmlFor={wgId}>
          <span>{t('tickets.field.workgroup')}</span>
          <select
            id={wgId}
            value={wg}
            disabled={wgs.length < 2 || busy}
            onChange={(event) => setChosen(event.target.value)}
            data-testid="tickets.capture.wg"
          >
            {wgs.map((id) => (
              <option key={id} value={id}>
                {name(id)}
              </option>
            ))}
          </select>
        </label>
        <TicketForm
          org={org}
          wgs={[wg]}
          values={values}
          onChange={setValues}
          disabled={busy}
          prefix="tickets.capture"
          layout="contents"
          focusTitle
        />
      </div>
      {code !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="tickets.capture.error" data-code={code}>
          {code === 'request_invalid'
            ? t('tickets.capture.invalid')
            : t('tickets.capture.failed', { reason: error(code).title })}
        </p>
      )}
      <div className="dw-capture-actions">
        <button
          type="submit"
          className="dw-btn dw-btn-primary"
          disabled={busy || values.title.trim() === ''}
          data-testid="tickets.capture.submit"
        >
          {t('tickets.capture.submit')}
        </button>
        <button
          type="button"
          className="dw-btn dw-btn-ghost"
          disabled={busy}
          onClick={close}
          data-testid="tickets.capture.cancel"
        >
          {t('tickets.capture.cancel')}
        </button>
      </div>
    </form>
  ) : null;
  const pieces: CapturePieces = { toggle, status, card };
  if (parts) return <>{parts(pieces)}</>;
  return (
    <div className="dw-capture-block">
      {toggle}
      {status}
      {card}
    </div>
  );
}
