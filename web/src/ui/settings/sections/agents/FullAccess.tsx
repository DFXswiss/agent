// The dialog in which the person confirms the full access of their agents (`core/agents/grant.ts`, ADR-4749 group C):
// it names every agent that waits for it, what an agent may then do without asking, and how to end it. One
// confirmation covers them all, and only its confirm button signs.
import { useState } from 'react';
import { grantable, grantFullAccess } from '../../../../core/agents/grant';
import '../../../../core/i18n/lazy/agents';
import { actionErrorCode } from '../../../../core/org/batch';
import type { AgentEntry } from '../../../../core/store/slices/agents';
import type { Store } from '../../../../core/store/store';
import { useI18n } from '../../../i18n';
import { DIALOG_BUTTON, DialogActions } from '../../../responsive/Sheet';
import { Dialog } from '../../../screens/members/Dialog';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';

const PRIMARY = 'min-h-11 rounded-lg bg-blue-700 px-4 text-sm font-semibold text-white disabled:opacity-60';

/** Whether the agent waits for the person's confirmation: the hub lists it with full access, it has a key of its own,
 *  and one of the person's verified logs names no kind of access for it. */
export const awaitsFullAccess = (store: Store, entry: AgentEntry): boolean =>
  entry.fullAccess === true && entry.ownIdentity && grantable(store, entry.agentId);

/** `entry` and every other agent of the person's list that waits as well, each once. */
function together(store: Store, entry: AgentEntry): AgentEntry[] {
  const seen = new Set([entry.agentId]);
  const others = (store.getState().agents.entries ?? []).filter((other) => {
    if (seen.has(other.agentId) || !awaitsFullAccess(store, other)) return false;
    seen.add(other.agentId);
    return true;
  });
  return [entry, ...others];
}

export function FullAccessDialog(props: { readonly entry: AgentEntry; readonly onClose: () => void }) {
  const { entry, onClose } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  // read once: the list does not shrink under the person while the entries are written
  const [agents] = useState(() => together(app.store, entry));
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const names = agents.map((agent) => agent.label?.name ?? t('agents.unknown'));
  const confirm = async () => {
    setBusy(true);
    setFailure(null);
    try {
      await grantFullAccess(
        { ...app.tasks, prefs: app.prefs },
        agents.map((agent) => agent.agentId),
      );
      onClose();
    } catch (error) {
      setFailure(actionErrorCode(error));
      setBusy(false);
    }
  };
  return (
    <Dialog title={t('agents.full.title', { name: names.join(', ') })} testId="agents.full" busy={busy} onClose={onClose}>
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
