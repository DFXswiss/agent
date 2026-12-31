// The person's approval keys for the one-step production release: on the list of the open release pull requests while the
// hub has the feature `pulls_one_page` on (ADR-1516 section 15), else on a workgroup's pull request page. It shows also
// while no release pull request is open: an operator allowlists a key before it can approve. Only within the release flow
// of DFXswiss/agent: it shows only to a person who holds a live release grant of that repository into `main` in this
// workgroup (ADR-1660, `opensReleaseFlow`), and only while the hub serves merge requests.
// Calm (ADR-796): the title and one control, which say what the card is for (C15); the approval keys open in a dialog
// and are read only then. Every read goes through the Agent API.
import { useCallback, useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { holdsGrant } from '../../core/merges/api';
import { opensReleaseFlow, releaseKeysPath } from '../../core/release/approvalKeys';
import { requestErrorCode } from '../../core/requests/client';
import { mergeRequestsOn } from '../../core/work/features';
import { Card } from '../calm/Card';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Sheet } from '../responsive/Sheet';
import { BUTTON } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { ApprovalKeys } from './ApprovalKeys';
import '../../core/i18n/lazy/release';

/** The read of a fact of the release: `code` of a read that failed, else null; `reload` reads again. */
export interface ReleaseRead {
  readonly code: string | null;
  readonly reload: () => void;
}

/** Whether the caller holds a live release grant of the one-step release in `wg` (`held`): null until known, false on
 *  any failure, which `code` names (an entry is a convenience and hides; the page of the approval says it). */
export function useReleaseGrant(wg: string, on: boolean): ReleaseRead & { readonly held: boolean | null } {
  const { app } = useAppEnv();
  const [found, setFound] = useState<{
    readonly wg: string;
    readonly held: boolean;
    readonly code: string | null;
  } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!on || app.userId === null) return undefined;
    let live = true;
    const person = app.userId;
    holdsGrant(app.tasks, wg, person, (grant) => opensReleaseFlow(grant, person, app.tasks.now())).then(
      (held) => live && setFound({ wg, held, code: null }),
      (error: unknown) => live && setFound({ wg, held: false, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, wg, on, round]);
  const reload = useCallback(() => {
    setFound(null);
    setRound((before) => before + 1);
  }, []);
  const known = on && found !== null && found.wg === wg ? found : null;
  return { held: known?.held ?? null, code: known?.code ?? null, reload };
}

export function ReleaseCard({ org, wg }: { readonly org: string; readonly wg: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const { held } = useReleaseGrant(wg, on);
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
