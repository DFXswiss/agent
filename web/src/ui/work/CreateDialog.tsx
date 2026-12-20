// "Create" from everywhere (ADR-906 section 10; work package WM-18): the one capture form (`CaptureForm.tsx`, there is no
// second form) in the one dialog of the client (`Sheet`), preset from where the person is when it opens
// (`capturePreset` of `core/work/capture.ts`: the workgroup and the topic of the page). The form offers the workgroups
// the person may write, the preset one first. After the capture the dialog says so, links the new task and offers
// "Create another" (its first field takes the focus); the focus moves to the link, never to the page's body. "Cancel"
// closes the dialog, and so does Escape - except while the form holds work a close would lose: a capture on its way, a
// sealed request kept for its retry after a lost answer, a captured task whose type, parent or fields wait for "Save"
// (`onHolding`); then only the form's buttons close it, so no second task can follow a lost answer.
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { workgroupRows } from '../../core/org/workgroups';
import { writableWorkgroups } from '../../core/tasks/send';
import { capturePreset, presetFirst } from '../../core/work/capture';
import { useI18n } from '../i18n';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../responsive/Sheet';
import { CaptureForm } from '../screens/tasks/CaptureForm';
import { useDirectory, useOrgView } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import '../../core/i18n/lazy/worknav';

export default function CreateDialog({ org, onClose }: { readonly org: string; readonly onClose: () => void }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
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
  // a new form after "Create another" (its state starts empty)
  const [round, setRound] = useState(0);
  // the form holds work a close would lose (a request on its way, a request kept for its retry, a captured task whose
  // fields wait): Escape is ignored then, the form's own buttons close the dialog
  const [holding, setHolding] = useState(false);
  const shown = useRef<HTMLAnchorElement>(null);
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (done !== null) shown.current?.focus();
  }, [done]);
  // "Create another": the new form's first field takes the focus the button had, never the page's body
  useEffect(() => {
    if (round > 0) body.current?.querySelector<HTMLElement>('[data-testid="tickets.capture.title"]')?.focus();
  }, [round]);
  const name = (wg: string) => names.get(wg) || t('shell.sidebar.unnamed');
  return (
    <Sheet title={t('worknav.create.title')} testId="work.create.dialog" onClose={onClose} busy={holding}>
      <div ref={body} className="contents" data-testid="work.create.body">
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
          <CaptureForm
            key={round}
            org={org}
            wgs={wgs}
            name={name}
            open
            onOpenChange={() => undefined}
            preset={preset}
            onClosed={(task) => {
              setHolding(false);
              if (task === null) onClose();
              else setDone(task);
            }}
            onHolding={setHolding}
          />
        )}
      </div>
    </Sheet>
  );
}
