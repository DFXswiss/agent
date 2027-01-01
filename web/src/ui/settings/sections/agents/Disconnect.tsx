// The dialog that disconnects one agent or all of them (11-agent-access.md section 5.3, ADR-082 section 9.1), of the
// section "Connected agents" and of its list page: it says that the agent loses all access at once, keeps what it has
// already read, is removed from every organization with its keys replaced, and – for an agent that held a copy of the
// user's identity – that this copy keeps opening what is encrypted for the user. It stays open while the log clean-up
// runs right after the revocation (`revokeAgent`).
import { useState } from 'react';
import { revokeAgent, revokeAllAgents } from '../../../../core/agents/revoke';
import '../../../../core/i18n/lazy/agents';
import { requestErrorCode } from '../../../../core/requests/client';
import type { AgentEntry } from '../../../../core/store/slices/agents';
import { useI18n } from '../../../i18n';
import { DIALOG_BUTTON, DialogActions } from '../../../responsive/Sheet';
import { Dialog } from '../../../screens/members/Dialog';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';

const DANGER = 'min-h-11 rounded-lg bg-red-700 px-4 text-sm font-semibold text-white disabled:opacity-60';

/** `all`: every agent; else the agent to disconnect. */
export type DisconnectTarget = 'all' | AgentEntry;

export function DisconnectDialog(props: {
  readonly target: DisconnectTarget;
  /** Whether a live agent holds a copy of the account key (the hub's word), for the target `all`. */
  readonly liveHeld: boolean;
  readonly onClose: () => void;
  /** The agents changed: the list is read again. */
  readonly onDone: () => void;
}) {
  const { target, onClose, onDone } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const disconnect = async () => {
    setBusy(true);
    setFailure(null);
    try {
      // imported statically: the settings and `revoke` share the lazy chunk, and an import inside one chunk has no
      // chunk whose integrity it could check (`src/core/assets/integrity.ts`)
      const context = { ...app.tasks, prefs: app.prefs };
      if (target === 'all') await revokeAllAgents(context);
      else await revokeAgent(context, target.agentId);
      onDone();
      onClose();
    } catch (error) {
      setFailure(requestErrorCode(error));
      setBusy(false);
    }
  };
  const name = target === 'all' ? '' : (target.label?.name ?? t('agents.unknown'));
  const held = target === 'all' ? props.liveHeld : target.heldIdentity;
  return (
    <Dialog
      title={target === 'all' ? t('agents.dialog.all-title') : t('agents.dialog.title', { name })}
      testId="agents.dialog"
      busy={busy}
      onClose={onClose}
    >
      <p data-testid="agents.dialog.body">{target === 'all' ? t('agents.dialog.all-body') : t('agents.dialog.body')}</p>
      {held && (
        <p className="font-semibold" data-testid="agents.dialog.held">
          {t('agents.dialog.held')}
        </p>
      )}
      {busy && (
        <p role="status" data-testid="agents.dialog.cleaning">
          {t('agents.dialog.cleaning')}
        </p>
      )}
      {failure !== null && (
        <p role="alert" data-testid="agents.dialog.failed" data-code={failure}>
          {t('agents.dialog.failed', { reason: reason(failure) })}
        </p>
      )}
      <DialogActions>
        <button
          type="button"
          className={DIALOG_BUTTON}
          onClick={onClose}
          disabled={busy}
          data-testid="agents.dialog.cancel"
        >
          {t('agents.dialog.cancel')}
        </button>
        <button
          type="button"
          className={DANGER}
          onClick={() => void disconnect()}
          disabled={busy}
          data-testid="agents.dialog.confirm"
        >
          {target === 'all' ? t('agents.disconnect-all') : t('agents.disconnect')}
        </button>
      </DialogActions>
    </Dialog>
  );
}
