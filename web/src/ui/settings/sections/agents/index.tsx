// Settings section "Connected agents" (06-web.md section 8.3, 11-agent-access.md section 5.3): the orchestrators of the
// user (ADR-432: any number at once, every confirmed or active agent) and below them the earlier agents, of each the
// newest ten from `GET /v1/me/agents` with the hub's total and the way to the list page (`AgentsScreen.tsx`), each with
// name and computer (opened from the sealed label; "Unknown agent" when it does not open), its kind (local, or on the
// platform in a session), created, last used and state; "Disconnect" per entry and "Disconnect all agents" after a
// dialog that says the agent loses all access at once and keeps what it has already read, that it is removed from every
// organization with its keys replaced, and – for an agent that held a copy of the user's identity (`held_identity`,
// paired before ADR-082) – that this copy keeps opening what is encrypted for the user. The log clean-up runs right
// after the revocation (`revokeAgent`: the log job of every org, the job `agents` removes the agent with its rotations,
// the credential key is rotated); the dialog stays open meanwhile. `?agent=connected|failed` (the agent's redirect
// after a pairing) is only a hint above the list; the state shown is always the hub's. Above the list, the
// organizations that wait for the user's explicit confirmation after a re-pairing or a disconnect (`Unconfirmed`,
// ADR-082 section 9.1 as amended). Where the agent runs: "Runs on another computer" (ADR-067), "On DFX hardware, in a
// session of one of your tasks" for the orchestrator session (ADR-082 section 6; revoked with the reason
// `session_ended` when the session ends) or, for another agent with its own key, on its computer. While an agent is
// active, the part "Made on production by your agents" (`Production.tsx`, ADR-5312 section 12) follows the
// orchestrators: what the agents with full access made with their own keys, with "Take over" and "Disconnect agent".
import { useCallback, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import '../../../../core/i18n/lazy/agents';
import type { AgentEntry } from '../../../../core/store/slices/agents';
import { Overview, OVERVIEW_LIMIT } from '../../../calm/Overview';
import { type Column, ResponsiveTable } from '../../../calm/ResponsiveTable';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { useI18n } from '../../../i18n';
import type { SettingsSection } from '../../../registries/settings-sections';
import { PRESENCE_REFRESH_MS } from '../../../screens/devices/presence';
import { PART, PART_HEAD, PART_TITLE } from '../../../screens/task/look';
import { useAppEnv } from '../../../shell/context';
import { useReason } from '../github/reason';
import { DisconnectDialog, type DisconnectTarget } from './Disconnect';
import { Production } from './Production';
import {
  agentAttributes,
  AgentCreated,
  agentKey,
  AgentMenu,
  AGENTS_PATH,
  AgentStateLabel,
  AgentTitle,
  AgentUsed,
  useAgentPages,
} from './rows';
import { Unconfirmed } from './Unconfirmed';

/** "Disconnect all agents" in the head of the part: a quiet action (as the design's card tools) in red. */
const QUIET_DANGER =
  'ml-auto inline-flex min-h-11 items-center justify-center rounded-lg px-2 text-xs font-medium text-red-800 hover:bg-gray-100 md:min-h-8';

/** The agents as the card table of the DFX Work design: the agent with where it runs, its state as ring and word, last
 *  used and connected; `onDisconnect` gives a live one (an orchestrator) the row's menu with "Disconnect", the history
 *  has nothing left to disconnect. */
function AgentTable(props: {
  readonly entries: readonly AgentEntry[];
  readonly label: string;
  readonly testId: string;
  readonly onDisconnect: ((entry: AgentEntry) => void) | null;
}) {
  const { entries, onDisconnect } = props;
  const { t } = useI18n();
  const columns: Column<AgentEntry>[] = [
    { id: 'agent', header: t('agents.col.agent'), kind: 'title', cell: (entry) => <AgentTitle entry={entry} /> },
    { id: 'state', header: t('agents.col.state'), kind: 'status', cell: (entry) => <AgentStateLabel entry={entry} /> },
    { id: 'used', header: t('agents.col.used'), kind: 'time', cell: (entry) => <AgentUsed entry={entry} /> },
    { id: 'created', header: t('agents.col.created'), kind: 'time', cell: (entry) => <AgentCreated entry={entry} /> },
  ];
  if (onDisconnect !== null) {
    columns.push({
      id: 'menu',
      header: t('agents.col.actions'),
      kind: 'menu',
      cell: (entry) => <AgentMenu entry={entry} onDisconnect={onDisconnect} />,
    });
  }
  return (
    // the card table spans the card's width as the design's tables in a card do
    <div className="-mx-4 min-w-0">
      <ResponsiveTable
        label={props.label}
        columns={columns}
        rows={entries}
        limit={OVERVIEW_LIMIT}
        getKey={agentKey}
        rowAttributes={agentAttributes}
        testId={props.testId}
      />
    </div>
  );
}

export function AgentsSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [params] = useSearchParams();
  const hint = params.get('agent');
  const [turn, setTurn] = useState(0);
  const [target, setTarget] = useState<DisconnectTarget | null>(null);
  const live = useAgentPages('live', turn, OVERVIEW_LIMIT);
  const ended = useAgentPages('ended', turn, OVERVIEW_LIMIT);
  const load = useCallback(() => setTurn((value) => value + 1), []);
  // the agents' state and last use change without a frame: read again while the section is open, as often as the
  // presence of devices is read (owner rule 2026-12-10)
  useFreshReload(app.store, load, PRESENCE_REFRESH_MS);
  const code = live.code ?? ended.code;
  const known = live.rows !== null && ended.rows !== null;
  const orchestrators = live.rows ?? [];
  const history = ended.rows ?? [];
  const none = orchestrators.length === 0 && history.length === 0;
  return (
    <div className="flex flex-col gap-4" data-testid="agents.section">
      {(hint === 'connected' || hint === 'failed') && (
        <p role="status" className="text-sm text-gray-700" data-testid={`agents.hint.${hint}`}>
          {t(`agents.hint.${hint}`)}
        </p>
      )}
      {code !== null && (
        <div role="alert" className="flex flex-wrap items-center gap-2" data-testid="agents.load-failed">
          <span>{t('agents.load-failed', { reason: reason(code) })}</span>
          <button type="button" className="min-h-11 underline" onClick={load} data-testid="agents.retry">
            {t('agents.retry')}
          </button>
        </div>
      )}
      <Unconfirmed />
      {!known && code === null && <p data-testid="agents.loading">{t('agents.loading')}</p>}
      {known && none && <p data-testid="agents.empty">{t('agents.empty')}</p>}
      {known && !none && (
        <section className={PART} data-testid="agents.main">
          <div className={PART_HEAD}>
            <h3 className={PART_TITLE}>{t('agents.main.title')}</h3>
            {orchestrators.length > 0 && (
              <button
                type="button"
                className={QUIET_DANGER}
                onClick={() => setTarget('all')}
                data-testid="agents.disconnect-all"
              >
                {t('agents.disconnect-all')}
              </button>
            )}
          </div>
          {orchestrators.length === 0 ? (
            <p className="text-sm text-gray-700" data-testid="agents.main.none">
              {t('agents.main.none')}
            </p>
          ) : (
            <Overview
              total={live.total}
              more={live.more}
              allTo={AGENTS_PATH}
              filters={{ state: 'live' }}
              testId="agents.main.newest"
            >
              <AgentTable
                entries={orchestrators}
                label={t('agents.main.title')}
                testId="agents.list"
                onDisconnect={setTarget}
              />
            </Overview>
          )}
        </section>
      )}
      {/* only an active agent has rows there: without one the hub answers none, and nothing is asked */}
      {known && orchestrators.some((entry) => entry.state === 'active') && (
        <Production entries={orchestrators} turn={turn} onDisconnect={setTarget} />
      )}
      {known && history.length > 0 && (
        <section className={PART} data-testid="agents.history">
          <h3 className={PART_TITLE}>{t('agents.history.title')}</h3>
          <Overview
            total={ended.total}
            more={ended.more}
            allTo={AGENTS_PATH}
            filters={{ state: 'ended' }}
            testId="agents.history.newest"
          >
            <AgentTable
              entries={history}
              label={t('agents.history.title')}
              testId="agents.history.table"
              onDisconnect={null}
            />
          </Overview>
        </section>
      )}
      {target !== null && (
        <DisconnectDialog target={target} liveHeld={live.liveHeld} onClose={() => setTarget(null)} onDone={load} />
      )}
    </div>
  );
}

// no number beside the card's title: the connected orchestrators are a filter of the listed agents by their state,
// and the hub sends no such figure (rule E-58)
export const section: SettingsSection = {
  id: 'agents',
  page: 'account',
  order: 20,
  titleKey: 'agents.title',
  Component: AgentsSection,
};
