// "Create" from everywhere (ADR-906 section 10; work package WM-18): the one capture form (`CaptureForm.tsx`, there is no
// second form) in the one dialog of the client (`Sheet`), preset from where the person is when it opens
// (`capturePreset` of `core/work/capture.ts`: the workgroup and the topic of the page). The form offers the workgroups
// the person may write, the preset one first. After the capture the dialog says so, links the new task and offers
// "Create another" (its first field takes the focus); the focus moves to the link, never to the page's body. "Cancel"
// closes the dialog, and so does Escape - except while the form holds work a close would lose: a capture on its way, a
// sealed request kept for its retry after a lost answer, a captured task whose type, parent or fields wait for "Save"
// (`onHolding`); then only the form's buttons close it.
// A request whose answer was lost may have captured the task already. Its "Cancel" first says so ("Try again" sends the
// same request, "Close anyway" closes), and the request with what the form held is kept by the dialog's owner - the
// button "Create" (`draft`, `onKeep`) - not by the form, which the dialog unmounts: opened again, the dialog says that
// the last capture may have gone through and the form starts with it, so "Capture task" finishes it with the same task
// ID; "Start a new task" lets it go, said truthfully. So a lost answer is never followed by a second task unasked.
// The form hands each request to the owner the moment it goes, so a dialog closed while it is on its way - by another
// organization, also through Back or Forward - loses nothing: its answer, arriving later, clears it (captured, refused)
// or leaves it kept (lost); a type, parent or custom value whose write fails after the capture is kept as a captured
// task, and the dialog opened again shows the form with the captured task, what was not set and "Save" (the state
// machine of `CaptureDraft`). Opened while the request or the writes after its capture are still on their way
// (`sending`, `writing`), the dialog says so calmly - no form, no retry, no "Start a new task" - until their answer is
// in; then it offers what that answer left: the lost request, the captured task whose writes wait, or nothing - a blank
// form below what happened (captured, with the link to the task; refused, with its reason). The dialog decides from the
// owner's draft as it is now: "Start a new task" only for a lost request no submit is working on, and Escape ignored
// while the owner's request is on its way, also when it is the retry of the form shown.
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { workgroupRows } from '../../core/org/workgroups';
import { writableWorkgroups } from '../../core/tasks/send';
import { capturePreset, presetFirst } from '../../core/work/capture';
import { useI18n } from '../i18n';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../responsive/Sheet';
import { type CaptureDraft, CaptureForm, type CaptureSettled } from '../screens/tasks/CaptureForm';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/worknav';

/** The title of a new form, when it is enabled (a captured task's title is fixed). */
const TITLE = '[data-testid="tickets.capture.title"]:not(:disabled)';
/** Any enabled control, the first of which takes the focus when the title cannot; never the (i) of an explanation, which
 *  stands beside the form's heading and stays enabled beside a field that is off. */
const CONTROL =
  'input:not(:disabled), select:not(:disabled), textarea:not(:disabled), ' +
  'button:not(:disabled):not([aria-haspopup="dialog"]), a[href]';

/** Whether the owner's capture still waits for an answer: its request or the writes after its capture. */
const waiting = (draft: CaptureDraft | null) => draft?.state === 'sending' || draft?.state === 'writing';

export default function CreateDialog({
  org,
  onClose,
  draft,
  settled,
  onKeep,
}: {
  readonly org: string;
  readonly onClose: () => void;
  /** The capture the owner keeps (module comment). */
  readonly draft: CaptureDraft | null;
  /** How the owner's last capture ended when its own step let it go (read when a waiting capture settles). */
  readonly settled: CaptureSettled | null;
  readonly onKeep: (draft: CaptureDraft | null, settled?: CaptureSettled) => void;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const location = useLocation();
  // the place the dialog was opened from: read once, so the preset stays while the person fills the form
  const [preset] = useState(() => capturePreset(app.store.getState(), org, location.pathname, location.search));
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const names = useMemo(() => {
    if (state === null || userId === null) return new Map<string, string>();
    return new Map(workgroupRows(state, userId, directory).map((row) => [row.id, row.name ?? '']));
  }, [state, userId, directory]);
  const wgs = presetFirst(writableWorkgroups(state, userId), preset.wg);
  const [done, setDone] = useState<string | null>(null);
  // the capture the owner kept when the dialog opened: the form starts with it until it is done or let go
  const [resume, setResume] = useState(draft);
  // a new form after "Create another" (its state starts empty)
  const [round, setRound] = useState(0);
  // a capture still on its way when the dialog opened: the dialog follows its steps, and once its answer is in it takes
  // what it left (a new form for it) and says how it ended when nothing is left
  const [note, setNote] = useState<CaptureSettled | null>(null);
  if (waiting(resume) && draft !== resume) {
    setResume(draft);
    if (!waiting(draft)) {
      setNote(draft === null ? settled : null);
      setRound((value) => value + 1);
    }
  }
  // the form holds work a close would lose (a request on its way, a request kept for its retry, a captured task whose
  // fields wait): Escape is ignored then, the form's own buttons close the dialog
  const [holding, setHolding] = useState(false);
  // a submit of the form runs (from its first check to its last write)
  const [busy, setBusy] = useState(false);
  // the owner's draft as it is now, never the one the dialog opened with: "Start a new task" only for a lost request no
  // submit is working on, and Escape ignored while the owner's request is on its way
  const offerFresh = draft?.state === 'lost' && !busy;
  const shown = useRef<HTMLAnchorElement>(null);
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (done !== null) shown.current?.focus();
  }, [done]);
  // a new form ("Create another", "Start a new task", the answer a waiting dialog followed) takes the focus the button
  // had, never the page's body: its title, or - for a captured task, whose title is fixed - the first enabled control
  useEffect(() => {
    if (round === 0) return;
    const box = body.current!;
    (box.querySelector<HTMLElement>(TITLE) ?? box.querySelector<HTMLElement>(CONTROL))?.focus();
  }, [round]);
  // a submit disables the form's fields, so the focus on one of them would fall to the page's body: while it runs the
  // focus waits on the dialog's line that says so, and once it ends it goes back to the title or the first enabled
  // control
  const pending = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    const box = body.current!;
    if (busy) {
      const now = document.activeElement;
      if (!box.contains(now) || now!.matches(':disabled')) pending.current!.focus();
    } else if (document.activeElement === pending.current) {
      (box.querySelector<HTMLElement>(TITLE) ?? box.querySelector<HTMLElement>(CONTROL))?.focus();
    }
  }, [busy]);
  const name = (wg: string) => names.get(wg) || t('shell.sidebar.unnamed');
  return (
    <Sheet
      title={t('worknav.create.title')}
      testId="work.create.dialog"
      onClose={onClose}
      busy={holding || waiting(draft)}
    >
      <div ref={body} className="contents" data-testid="work.create.body">
        {/* the focus target while a submit runs, no live region: it is read once, when it takes the focus */}
        <p ref={pending} tabIndex={-1} className="sr-only" data-testid="work.create.busy">
          {busy ? t('worknav.create.busy') : ''}
        </p>
        {done !== null ? (
          <>
            <p role="status" data-testid="work.create.done">
              {t('worknav.create.done')}
            </p>
            <DialogActions>
              <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="work.create.close">
                {t('worknav.close')}
              </button>
              <button
                type="button"
                className={DIALOG_BUTTON}
                onClick={() => {
                  setDone(null);
                  setRound((value) => value + 1);
                }}
                data-testid="work.create.another"
              >
                {t('worknav.create.another')}
              </button>
              <Link
                ref={shown}
                className="inline-flex min-h-11 items-center rounded bg-blue-700 px-4 text-sm font-semibold text-white"
                to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(done)}`}
                onClick={onClose}
                data-testid="work.create.show"
              >
                {t('worknav.create.show')}
              </Link>
            </DialogActions>
          </>
        ) : waiting(resume) ? (
          <>
            <p role="status" data-testid="work.create.sending" data-state={resume!.state}>
              {resume!.state === 'writing' ? t('worknav.create.writing') : t('worknav.create.sending')}
            </p>
            <DialogActions>
              <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="work.create.close">
                {t('worknav.close')}
              </button>
            </DialogActions>
          </>
        ) : state === null || userId === null ? (
          <p role="status" data-testid="work.create.loading">
            {t('worknav.create.loading')}
          </p>
        ) : wgs.length === 0 ? (
          <>
            <p data-testid="work.create.none">{t('worknav.create.none')}</p>
            <DialogActions>
              <button type="button" className={DIALOG_BUTTON} onClick={onClose} data-testid="work.create.close">
                {t('worknav.close')}
              </button>
            </DialogActions>
          </>
        ) : (
          <>
            {note !== null && (
              <p
                className="flex flex-wrap items-center gap-x-2 text-sm"
                role="status"
                data-testid="work.create.settled"
                data-outcome={note.outcome}
              >
                {note.outcome === 'captured' ? (
                  <>
                    <span>{t('worknav.create.settled-captured')}</span>
                    <Link
                      className="flex min-h-11 items-center text-blue-800 underline"
                      to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(note.task)}`}
                      onClick={onClose}
                      data-testid="work.create.settled.show"
                    >
                      {t('worknav.create.show')}
                    </Link>
                  </>
                ) : (
                  t('worknav.create.settled-refused', { reason: error(note.code).title })
                )}
              </p>
            )}
            {resume?.state === 'lost' && offerFresh && (
              <div className="flex flex-col gap-2" data-testid="work.create.resume">
                <p className="text-sm" role="status" data-testid="work.create.resume.text">
                  {t('worknav.create.resume')}
                </p>
                <button
                  type="button"
                  className="min-h-11 self-start rounded border border-theme-border px-4 text-sm text-theme-text"
                  onClick={() => {
                    onKeep(null);
                    setResume(null);
                    setRound((value) => value + 1);
                  }}
                  data-testid="work.create.fresh"
                >
                  {t('worknav.create.fresh')}
                </button>
              </div>
            )}
            <CaptureForm
              key={round}
              org={org}
              wgs={wgs}
              name={name}
              open
              onOpenChange={() => undefined}
              preset={preset}
              resume={resume}
              onKeep={onKeep}
              onClosed={(task) => {
                setHolding(false);
                // the form unmounts with this render and cannot say that its submit ended
                setBusy(false);
                if (task === null) return onClose();
                // the capture is done: nothing is left to finish - the owner lets the kept request go here, since the
                // form unmounts in this render before its own effect could tell it
                onKeep(null);
                setResume(null);
                setNote(null);
                setDone(task);
              }}
              onHolding={setHolding}
              onBusy={setBusy}
            />
          </>
        )}
      </div>
    </Sheet>
  );
}
