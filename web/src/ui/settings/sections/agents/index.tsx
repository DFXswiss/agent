// Settings section "Connected agents" (06-web.md section 8.3, 11-agent-access.md section 5.3): every orchestrator of the
// user (ADR-432: any number at once, every confirmed or active agent, newest first) and below them the earlier agents
// from `GET /v1/me/agents`, each with name and computer (opened from the sealed label; "Unknown agent" when it does
// not open), its kind (local, or on the platform in a session), created, last used and state; "Disconnect" per entry and
// "Disconnect all agents" after a dialog that says the agent loses all access at once and keeps what it has already
// read, that it is removed from every organization with its keys replaced, and – for an agent that held a copy of the
// user's identity (`held_identity`, paired before ADR-082) – that this copy keeps opening what is encrypted for the
// user. The log clean-up runs right after the revocation (`revokeAgent`: the log job of every org, the job `agents`
// removes the agent with its rotations, the credential key is rotated); the dialog stays open meanwhile.
// `?agent=connected|failed` (the agent's redirect after a pairing) is only a hint above the list; the state shown is
// always the hub's. Above the list, the organizations that wait for the user's explicit confirmation after a
// re-pairing or a disconnect (`Unconfirmed`, ADR-082 section 9.1 as amended). Where the agent runs: "Runs on another computer" (ADR-067), "On DFX hardware, in a session of one of your tasks" for the
// orchestrator session (ADR-082 section 6; revoked with the reason `session_ended` when the session ends) or, for
// another agent with its own key, on its computer.
import { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { loadAgents } from '../../../../core/agents/list';
import { revokeAgent, revokeAllAgents } from '../../../../core/agents/revoke';
import { formatEventTime } from '../../../../core/i18n';
import { requestErrorCode } from '../../../../core/requests/client';
import { activeOrchestrators, type AgentEntry, LIVE_STATES } from '../../../../core/store/slices/agents';
import { useNow } from '../../../countdown/useNow';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { PRESENCE_REFRESH_MS } from '../../../screens/devices/presence';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { SettingsSection } from '../../../registries/settings-sections';
import { Dialog } from '../../../screens/members/Dialog';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { SecurityActivity } from './SecurityActivity';
import { Unconfirmed } from './Unconfirmed';
import '../../../../core/i18n/lazy/agents';

const BUTTON = 'min-h-11 rounded border border-gray-400 px-4';
const DANGER = 'min-h-11 rounded bg-red-700 px-4 text-white disabled:opacity-60';

function useTime(): (at: string) => string {
  const { locale } = useI18n();
  const now = useNow(false);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return (at) => formatEventTime(Date.parse(at), { locale, timeZone, now });
}

/** Where an agent runs: `platform` for an orchestrator in a session on DFX hardware, else `local`. */
const kindOf = (entry: AgentEntry): 'local' | 'platform' => (entry.sessionId === null ? 'local' : 'platform');

/** The text of each kind (the key of `local` is `kind.computer`: a key ending in `.local` reads as a host name). */
const KIND_TEXT = { local: 'agents.kind.computer', platform: 'agents.kind.platform' } as const;

/** An agent; `onDisconnect` for a live one (an orchestrator), null for one of the history, which has nothing left to
 *  disconnect. */
function Item({ entry, onDisconnect }: { readonly entry: AgentEntry; readonly onDisconnect: (() => void) | null }) {
  const { t } = useI18n();
  const time = useTime();
  const kind = kindOf(entry);
  return (
    <li
      className="flex flex-wrap items-center gap-4 py-2"
      data-testid="agents.item"
      data-agent={entry.agentId}
      data-state={entry.state}
      data-kind={kind}
    >
      <div className="flex min-w-0 flex-1 flex-col">
        <span className="break-words font-medium" data-testid="agents.item.name">
          {entry.label === null ? t('agents.unknown') : entry.label.name}
        </span>
        <span className="text-sm text-gray-700" data-testid="agents.item.kind">
          {t(KIND_TEXT[kind])}
        </span>
        {entry.label !== null && (
          <span className="break-words" data-testid="agents.item.host">
            {t('agents.host', { host: entry.label.host })}
          </span>
        )}
        {entry.remote && (
          <span className="text-sm font-semibold text-red-800" data-testid="agents.item.remote">
            {t('agents.remote')}
          </span>
        )}
        {entry.sessionId !== null && (
          <span className="text-sm text-gray-700" data-testid="agents.item.session" data-session={entry.sessionId}>
            {t('agents.runs.session')}
          </span>
        )}
        {!entry.remote && entry.sessionId === null && entry.ownIdentity && (
          <span className="text-sm text-gray-700" data-testid="agents.item.runs">
            {t('agents.runs.ownComputer')}
          </span>
        )}
        {entry.heldIdentity && (
          <span className="text-sm text-gray-700" data-testid="agents.item.held">
            {t('agents.held')}
          </span>
        )}
        <span className="text-sm text-gray-600" data-testid="agents.item.created">
          {t('agents.created', { time: time(entry.createdAt) })}
        </span>
        <span className="text-sm text-gray-600" data-testid="agents.item.last-used">
          {entry.lastUsedAt === null ? t('agents.never-used') : t('agents.last-used', { time: time(entry.lastUsedAt) })}
        </span>
        <span className="text-sm" data-testid="agents.item.state">
          {t(`agents.state.${entry.state}`)}
        </span>
      </div>
      {onDisconnect !== null && (
        <button type="button" className={BUTTON} onClick={onDisconnect} data-testid="agents.item.disconnect">
          {t('agents.disconnect')}
        </button>
      )}
    </li>
  );
}

/** `null`: closed; `all`: every agent; else the agent to disconnect. */
type Target = null | 'all' | AgentEntry;

export function AgentsSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [params] = useSearchParams();
  const hint = params.get('agent');
  const agents = useStore((state) => state.agents, app.store);
  const [target, setTarget] = useState<Target>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const load = useCallback(() => void loadAgents(app.tasks), [app]);
  useEffect(load, [load]);
  // the agents' state and last use change without a frame: read again while the section is open, as often as the
  // presence of devices is read (owner rule 2026-12-10)
  useFreshReload(app.store, load, PRESENCE_REFRESH_MS);
  const close = () => {
    setTarget(null);
    setFailure(null);
  };
  const disconnect = async () => {
    setBusy(true);
    setFailure(null);
    try {
      // imported statically: the settings and `revoke` share the lazy chunk, and an import inside one chunk has no
      // chunk whose integrity it could check (`src/core/assets/integrity.ts`)
      if (target === 'all') await revokeAllAgents(app.tasks);
      else await revokeAgent(app.tasks, target!.agentId);
      setTarget(null);
    } catch (error) {
      setFailure(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  const entries = agents.entries ?? [];
  const orchestrators = activeOrchestrators(entries);
  const history = entries.filter((entry) => !orchestrators.includes(entry));
  const anyLive = entries.some((entry) => LIVE_STATES.includes(entry.state));
  const name = target === null || target === 'all' ? '' : (target.label?.name ?? t('agents.unknown'));
  const held =
    target === 'all'
      ? entries.some((entry) => LIVE_STATES.includes(entry.state) && entry.heldIdentity)
      : target?.heldIdentity === true;
  return (
    <div className="flex flex-col gap-4" data-testid="agents.section">
      {(hint === 'connected' || hint === 'failed') && (
        <p role="status" className="rounded-lg border border-gray-300 p-4" data-testid={`agents.hint.${hint}`}>
          {t(`agents.hint.${hint}`)}
        </p>
      )}
      {agents.status === 'error' && (
        <div role="alert" className="flex flex-wrap items-center gap-2" data-testid="agents.load-failed">
          <span>{t('agents.load-failed', { reason: reason(agents.code!) })}</span>
          <button type="button" className="min-h-11 underline" onClick={load} data-testid="agents.retry">
            {t('agents.retry')}
          </button>
        </div>
      )}
      <Unconfirmed />
      {agents.entries === null && agents.status !== 'error' && (
        <p data-testid="agents.loading">{t('agents.loading')}</p>
      )}
      {agents.entries !== null && entries.length === 0 && <p data-testid="agents.empty">{t('agents.empty')}</p>}
      {entries.length > 0 && (
        <section className="flex flex-col gap-1" data-testid="agents.main">
          <h3 className="font-semibold">{t('agents.main.title')}</h3>
          <p className="text-sm text-gray-700">{t('agents.main.about')}</p>
          {orchestrators.length === 0 ? (
            <p data-testid="agents.main.none">{t('agents.main.none')}</p>
          ) : (
            <ul className="flex flex-col divide-y divide-gray-200" data-testid="agents.list">
              {orchestrators.map((entry) => (
                <Item key={entry.agentId} entry={entry} onDisconnect={() => setTarget(entry)} />
              ))}
            </ul>
          )}
        </section>
      )}
      {history.length > 0 && (
        <section className="flex flex-col gap-1" data-testid="agents.history">
          <h3 className="font-semibold">{t('agents.history.title')}</h3>
          <ul className="flex flex-col divide-y divide-gray-200">
            {history.map((entry) => (
              <Item key={entry.agentId} entry={entry} onDisconnect={null} />
            ))}
          </ul>
        </section>
      )}
      {anyLive && (
        <button type="button" className={DANGER} onClick={() => setTarget('all')} data-testid="agents.disconnect-all">
          {t('agents.disconnect-all')}
        </button>
      )}
      <SecurityActivity />
      {target !== null && (
        <Dialog
          title={target === 'all' ? t('agents.dialog.all-title') : t('agents.dialog.title', { name })}
          testId="agents.dialog"
          busy={busy}
          onClose={close}
        >
          <p data-testid="agents.dialog.body">
            {target === 'all' ? t('agents.dialog.all-body') : t('agents.dialog.body')}
          </p>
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
          <div className="flex flex-wrap gap-2">
            <button type="button" className={BUTTON} onClick={close} disabled={busy} data-testid="agents.dialog.cancel">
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
          </div>
        </Dialog>
      )}
    </div>
  );
}

export const section: SettingsSection = {
  id: 'agents',
  page: 'account',
  order: 20,
  titleKey: 'agents.title',
  Component: AgentsSection,
};
