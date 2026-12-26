// The first-use entry of the one-step production release on a workgroup's pull request page, also while no release
// pull request is open. Only within the release flow of DFXswiss/agent: it shows only to a person who holds a live
// release grant of that repository into `main` in this workgroup (ADR-1660, `opensReleaseFlow`), and only while the hub
// serves merge requests. Calm (ADR-796): one control, its purpose behind the (i) of the title; the approval keys open in a dialog and are read
// only then. Every read goes through the Agent API.
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { listGrants } from '../../core/merges/api';
import { opensReleaseFlow, REQUIRED_KEYS } from '../../core/release/approvalKeys';
import { mergeRequestsOn } from '../../core/work/features';
import { Card } from '../calm/Card';
import { Info } from '../calm/Info';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Sheet } from '../responsive/Sheet';
import { BUTTON } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { ApprovalKeys } from './ApprovalKeys';
import '../../core/i18n/lazy/release';

/** Whether the caller holds a live release grant of the one-step release in `wg`; false until known and on any
 *  failure (the entry is a convenience: the release action itself checks the grant again at the hub). */
export function useReleaseGrant(wg: string, on: boolean): boolean {
  const { app } = useAppEnv();
  const [held, setHeld] = useState<{ readonly wg: string; readonly held: boolean } | null>(null);
  useEffect(() => {
    if (!on || app.userId === null) return undefined;
    let live = true;
    listGrants(app.tasks, wg).then(
      (list) => {
        const now = app.tasks.now();
        if (live) setHeld({ wg, held: list.grants.some((grant) => opensReleaseFlow(grant, app.userId!, now)) });
      },
      () => live && setHeld({ wg, held: false }),
    );
    return () => {
      live = false;
    };
  }, [app, wg, on]);
  return on && held !== null && held.wg === wg && held.held;
}

export function ReleaseCard({ wg }: { readonly wg: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const held = useReleaseGrant(wg, on);
  const [open, setOpen] = useState(false);
  if (!held) return null;
  return (
    <Card
      title={t('release.title')}
      info={
        <Info topic={t('release.title')} testId="release.info">
          {t('release.intro')}
        </Info>
      }
      testId="release.card"
    >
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
            <ApprovalKeys needed={REQUIRED_KEYS} />
          </Sheet>,
          document.body,
        )}
    </Card>
  );
}
