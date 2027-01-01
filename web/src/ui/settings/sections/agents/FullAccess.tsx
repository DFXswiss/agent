// The dialog in which the person confirms the full access of an agent (`core/agents/grant.ts`, ADR-4749 group C): it
// names the agent, what it may then do without asking, and how to end it. Only its confirm button signs.
import { useState } from 'react';
import { grantFullAccess } from '../../../../core/agents/grant';
import '../../../../core/i18n/lazy/agents';
import { actionErrorCode } from '../../../../core/org/batch';
import type { AgentEntry } from '../../../../core/store/slices/agents';
import { useI18n } from '../../../i18n';
import { DIALOG_BUTTON, DialogActions } from '../../../responsive/Sheet';
import { Dialog } from '../../../screens/members/Dialog';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';

const PRIMARY = 'min-h-11 rounded-lg bg-blue-700 px-4 text-sm font-semibold text-white disabled:opacity-60';

export function FullAccessDialog(props: { readonly entry: AgentEntry; readonly onClose: () => void }) {
  const { entry, onClose } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const confirm = async () => {
    setBusy(true);
    setFailure(null);
    try {
      await grantFullAccess({ ...app.tasks, prefs: app.prefs }, entry.agentId);
      onClose();
    } catch (error) {
      setFailure(actionErrorCode(error));
      setBusy(false);
    }
  };
  return (
    <Dialog
      title={t('agents.full.title', { name: entry.label?.name ?? t('agents.unknown') })}
      testId="agents.full"
      busy={busy}
      onClose={onClose}
    >
      <p data-testid="agents.full.body">{t('agents.full.body')}</p>
      {failure !== null && (
        <p role="alert" data-testid="agents.full.failed" data-code={failure}>
          {t('agents.full.failed', { reason: reason(failure) })}
        </p>
      )}
      <DialogActions>
        <button
          type="button"
          className={DIALOG_BUTTON}
          onClick={onClose}
          disabled={busy}
          data-testid="agents.full.cancel"
        >
          {t('agents.dialog.cancel')}
        </button>
        <button
          type="button"
          className={PRIMARY}
          onClick={() => void confirm()}
          disabled={busy}
          data-testid="agents.full.confirm"
        >
          {t('agents.full.confirm')}
        </button>
      </DialogActions>
    </Dialog>
  );
}
