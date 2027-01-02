// The person confirms the full access of their agents once (`core/agents/grant.ts`, ADR-4749 group C):
//
// - `FullAccessNotice`: one line above the list of "Connected agents" that names every agent that waits for the
//   confirmation, with the button that opens the dialog. It is the one place that says so.
// - `FullAccessDialog`: it names every agent that waits, what an agent may then do without asking, and how to end it.
//   One confirmation covers them all, and only its confirm button signs. The browser remembers the confirmed agents
//   (`Prefs.statedFull`) before it writes: an organization that does not take the statement yet is named once, and
//   the statement goes on there by itself (`carryFullAccess`, the job `agents`). The person is not asked again: the
//   dialog then has only "Close", and neither the notice nor a row's menu offers a remembered agent.
import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { AppSession } from '../../../../core/account/session';
import { grantable, grantFullAccess } from '../../../../core/agents/grant';
import '../../../../core/i18n/lazy/agents';
import { actionErrorCode } from '../../../../core/org/batch';
import type { AgentEntry } from '../../../../core/store/slices/agents';
import type { Store } from '../../../../core/store/store';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { DIALOG_BUTTON, DialogActions } from '../../../responsive/Sheet';
import { Dialog } from '../../../screens/members/Dialog';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';

const PRIMARY = 'min-h-11 rounded-lg bg-blue-700 px-4 text-sm font-semibold text-white disabled:opacity-60';

/** Whether a log of the person still owes the agent's full access: the hub lists it with full access, it has a key of
 *  its own, and one of the person's verified logs names no kind of access for it. */
export const owesFullAccess = (store: Store, entry: AgentEntry): boolean =>
  entry.fullAccess === true && entry.ownIdentity && grantable(store, entry.agentId);

/** The agents the person confirmed in this browser, read when asked. */
export type Remembered = () => readonly string[];

/** Whether the agent waits for the person's confirmation: a log owes its full access, and the person did not confirm
 *  it in this browser yet (`remembered`, `Prefs.statedFull`; read only for an agent a log owes). */
export const awaitsFullAccess = (store: Store, entry: AgentEntry, remembered: Remembered = () => []): boolean =>
  owesFullAccess(store, entry) && !remembered().includes(entry.agentId);

/** `Remembered` of the signed-in person of `app`. */
export const rememberedOf =
  (app: AppSession): Remembered =>
  () => {
    const user = app.store.getState().me.userId;
    return user === null ? [] : app.prefs.statedFull(user);
  };

// What the parts of this page share: how often a dialog took a confirmation (each part judges again then), and the
// agents a dialog of this page writes the statement for itself (the notice leaves those to it).
let confirmations = 0;
const listeners = new Set<() => void>();
const inHand = new Set<string>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

function confirmed(agents: readonly string[]): void {
  for (const agent of agents) inHand.add(agent);
  confirmations += 1;
  for (const listener of [...listeners]) listener();
}

/** Changes whenever a dialog took a confirmation. */
export const useConfirmations = (): number => useSyncExternalStore(subscribe, () => confirmations);

/** `entry` and every other agent of the person's list that waits as well, each once. */
function together(store: Store, entry: AgentEntry, remembered: Remembered): AgentEntry[] {
  const seen = new Set([entry.agentId]);
  const others = (store.getState().agents.entries ?? []).filter((other) => {
    if (seen.has(other.agentId) || !awaitsFullAccess(store, other, remembered)) return false;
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
  const [agents] = useState(() => together(app.store, entry, rememberedOf(app)));
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const ids = agents.map((agent) => agent.agentId);
  const names = agents.map((agent) => agent.label?.name ?? t('agents.unknown'));
  const title = t('agents.full.title', { name: names.join(', ') });
  const confirm = async () => {
    setBusy(true);
    setFailure(null);
    // the confirmation is given here, once: what a log does not take now follows without the person
    const user = app.store.getState().me.userId;
    if (user !== null) app.prefs.addStatedFull(user, ids);
    confirmed(ids);
    try {
      await grantFullAccess(app.tasks, ids);
      onClose();
    } catch (error) {
      setFailure(actionErrorCode(error));
      setBusy(false);
    }
  };
  return (
    <Dialog title={title} testId="agents.full" busy={busy} onClose={onClose}>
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
          {failure === null ? t('agents.dialog.cancel') : t('agents.full.close')}
        </button>
        {failure === null && (
          <button
            type="button"
            className={PRIMARY}
            onClick={() => void confirm()}
            disabled={busy}
            data-testid="agents.full.confirm"
          >
            {t('agents.full.confirm')}
          </button>
        )}
      </DialogActions>
    </Dialog>
  );
}

/** The one line that says which agents wait for the confirmation (module comment); nothing while none waits. For an
 *  agent the person confirmed here and a log still owes, it writes the statement without a word when the list opens. */
export function FullAccessNotice({ entries }: { readonly entries: readonly AgentEntry[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [asked, setAsked] = useState<AgentEntry | null>(null);
  const orgs = useStore((state) => state.orgs, app.store);
  const taken = useConfirmations();
  const [waiting, owed] = useMemo(() => {
    // the preferences are read only for an agent a log owes
    const owing = entries.filter((entry) => owesFullAccess(app.store, entry));
    const remembered = owing.length === 0 ? [] : rememberedOf(app)();
    const known = (entry: AgentEntry) => remembered.includes(entry.agentId);
    const carry = owing.filter((entry) => known(entry) && !inHand.has(entry.agentId));
    return [owing.filter((entry) => !known(entry)), carry];
    // eslint-disable-next-line react-hooks/exhaustive-deps -- judged again when the logs change or a dialog confirmed
  }, [app, entries, orgs, taken]);
  const carried = owed.map((entry) => entry.agentId).join();
  useEffect(() => {
    if (carried !== '') void grantFullAccess(app.tasks, carried.split(',')).catch(() => undefined);
  }, [app, carried]);
  const [first] = waiting;
  const names = waiting.map((entry) => entry.label?.name ?? t('agents.unknown'));
  return (
    <>
      {first !== undefined && (
        <div role="status" className="flex flex-wrap items-center gap-2 text-sm" data-testid="agents.full.notice">
          <span>{t('agents.full.notice', { name: names.join(', ') })}</span>
          <button
            type="button"
            className={PRIMARY}
            onClick={() => setAsked(first)}
            data-testid="agents.full.notice.open"
          >
            {t('agents.full.open')}
          </button>
        </div>
      )}
      {asked !== null && <FullAccessDialog entry={asked} onClose={() => setAsked(null)} />}
    </>
  );
}
