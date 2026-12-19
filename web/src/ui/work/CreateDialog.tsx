// "Create" from everywhere (ADR-906 section 10; work package WM-18): the one capture form (`CaptureForm.tsx`, there is no
// second form) in the one dialog of the client (`Sheet`), preset from where the person is when it opens
// (`capturePreset` of `core/work/capture.ts`: the workgroup and the topic of the page). The form offers the workgroups
// the person may write, the preset one first. After the capture the dialog says so, links the new task and offers
// "Create another"; the focus moves to the link, never to the page's body. "Cancel" closes the dialog, and so does
// Escape while nothing is sent.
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
  const shown = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    if (done !== null) shown.current?.focus();
  }, [done]);
  const name = (wg: string) => names.get(wg) || t('shell.sidebar.unnamed');
  return (
    <Sheet title={t('worknav.create.title')} testId="work.create.dialog" onClose={onClose}>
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
          onClosed={(task) => (task === null ? onClose() : setDone(task))}
        />
      )}
    </Sheet>
  );
}
