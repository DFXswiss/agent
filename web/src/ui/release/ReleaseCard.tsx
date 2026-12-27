// The person's approval keys for the one-step production release on a workgroup's pull request page, also while no
// release pull request is open: an operator allowlists a key before it can approve. Only within the release flow of
// DFXswiss/agent: it shows only to a person who holds a live release grant of that repository into `main`
// in this workgroup (ADR-1660, `opensReleaseFlow`), and only while the hub serves merge requests.
// Calm (ADR-796): the title and one control, which say what the card is for (C15); the approval keys open in a dialog
// and are read only then. Every read goes through the Agent API.
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { holdsGrant } from '../../core/merges/api';
import { opensReleaseFlow, releaseKeysPath } from '../../core/release/approvalKeys';
import { mergeRequestsOn } from '../../core/work/features';
import { Card } from '../calm/Card';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Sheet } from '../responsive/Sheet';
import { BUTTON } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { ApprovalKeys } from './ApprovalKeys';
import '../../core/i18n/lazy/release';

/** Whether the caller holds a live release grant of the one-step release in `wg`; null until known, false on any
 *  failure (the entry is a convenience: the release action itself checks the grant again at the hub). */
export function useReleaseGrant(wg: string, on: boolean): boolean | null {
  const { app } = useAppEnv();
  const [held, setHeld] = useState<{ readonly wg: string; readonly held: boolean } | null>(null);
  useEffect(() => {
    if (!on || app.userId === null) return undefined;
    let live = true;
    const person = app.userId;
    holdsGrant(app.tasks, wg, person, (grant) => opensReleaseFlow(grant, person, app.tasks.now())).then(
      (found) => live && setHeld({ wg, held: found }),
      () => live && setHeld({ wg, held: false }),
    );
    return () => {
      live = false;
    };
  }, [app, wg, on]);
  return on && held !== null && held.wg === wg ? held.held : null;
}

export function ReleaseCard({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const held = useReleaseGrant(wg, on);
  const [open, setOpen] = useState(false);
  if (held !== true) return null;
  return (
    <Card title={t('release.title')} testId="release.card">
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <button
          type="button"
          className={`${BUTTON} self-start`}
          aria-haspopup="dialog"
          onClick={() => setOpen(true)}
          data-testid="release.keys.open"
        >
          {t('release.keys.open')}
        </button>
      </div>
      {open &&
        createPortal(
          <Sheet
            title={t('release.keys.title')}
            testId="release.keys.dialog"
            onClose={() => setOpen(false)}
            dismiss={t('release.keys.close')}
            dismissTestId="release.keys.close"
          >
            <ApprovalKeys allTo={releaseKeysPath(org, wg)} />
          </Sheet>,
          document.body,
        )}
    </Card>
  );
}
