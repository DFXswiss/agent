// The connected agents as the section "Connected agents" and its list page show them (06-web.md section 8.3): one half
// of the list read page by page from the hub (`loadAgentPage`), and the parts of a row – name and computer from the
// sealed label ("Unknown agent" when it does not open), where the agent runs, its state, last used and connected.
import { useCallback, useMemo, useState } from 'react';
import { type AgentHalf, loadAgentPage } from '../../../../core/agents/list';
import { exactTime, relativeTime } from '../../../../core/calm/time';
import '../../../../core/i18n/lazy/agents';
import { activeOrchestrators, type AgentEntry } from '../../../../core/store/slices/agents';
import type { Store, StoreState } from '../../../../core/store/store';
import { RowMenu } from '../../../calm/RowMenu';
import { StateLabel } from '../../../calm/StateLabel';
import type { Tone } from '../../../calm/tone';
import type { AskedView } from '../../../calm/useHubView';
import { useNow } from '../../../countdown/useNow';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { usePagedList } from '../../../screens/members/usePagedList';
import { useAppEnv } from '../../../shell/context';
import { awaitsFullAccess, FullAccessDialog, rememberedOf, useConfirmations } from './FullAccess';

export const AGENTS_PATH = '/settings/agents';

export const agentKey = (entry: AgentEntry): string => entry.agentId;

/** Where an agent runs: `platform` for an orchestrator in a session on DFX hardware, else `local`. */
const kindOf = (entry: AgentEntry): 'local' | 'platform' => (entry.sessionId === null ? 'local' : 'platform');

/** The text of each kind (the key of `local` is `kind.computer`: a key ending in `.local` reads as a host name). */
const KIND_TEXT = { local: 'agents.kind.computer', platform: 'agents.kind.platform' } as const;

/** The ring of an agent's state: active is running, a confirmed one waits for the agent, the rest is over. */
const STATE_TONE: Readonly<Record<AgentEntry['state'], Tone>> = {
  active: 'good',
  confirmed: 'warn',
  expired: 'neutral',
  revoked: 'neutral',
};

export const agentAttributes = (entry: AgentEntry) => ({
  'data-testid': 'agents.item',
  'data-agent': entry.agentId,
  'data-state': entry.state,
  'data-kind': kindOf(entry),
});

/** The IDs of the user's live agents as the client last loaded the whole list (the shell's banner, a disconnect); null
 *  before that. */
const liveAgents = ({ agents }: StoreState): string | null =>
  agents.entries && activeOrchestrators(agents.entries).map(agentKey).join();

/** How often the live agents have changed since they are known. The first load is no change: the page reads by itself. */
function useLiveChanges(store: Store): number {
  const live = useStore(liveAgents, store);
  const [seen, setSeen] = useState({ live, changes: 0 });
  if (live !== seen.live) setSeen({ live, changes: seen.live === null ? 0 : seen.changes + 1 });
  return seen.changes;
}

/** The agents of `half` (null: all) newest first, `limit` a page; read again whenever `version` changes, and when the
 *  live agents changed elsewhere in the client ("Disconnect" of the shell's banner, a new agent). */
export function useAgentPages(half: AgentHalf | null, version: number, limit?: number, asked?: AskedView) {
  const { app } = useAppEnv();
  const { view, took } = asked ?? {};
  const changes = useLiveChanges(app.store);
  // the hub says it on every page: whether any live agent holds a copy of the account key
  const [liveHeld, setLiveHeld] = useState(false);
  const read = useCallback(
    async (before: string | null) => {
      const page = await loadAgentPage(app.tasks, half, before, limit, view);
      setLiveHeld(page.liveHeld);
      return took?.(page) ?? page;
    },
    [app, half, limit, view, took],
  );
  return { ...usePagedList(read, agentKey, `${version}/${changes}`), liveHeld };
}

/** A time of the table relative to now (the design's lists); `exact` the local date and time for its title. */
function useTime(): ((at: string) => string) & { readonly exact: (at: string) => string } {
  const { locale } = useI18n();
  const now = useNow(false);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return Object.assign((at: string) => relativeTime(Date.parse(at), { locale, timeZone, now }), {
    exact: (at: string) => exactTime(Date.parse(at), { locale, timeZone }),
  });
}

export function AgentTitle({ entry }: { readonly entry: AgentEntry }) {
  const { t } = useI18n();
  return (
    <span className="flex min-w-0 flex-col">
      <span className="break-words" data-testid="agents.item.name">
        {entry.label === null ? t('agents.unknown') : entry.label.name}
      </span>
      <span className="text-xs font-normal text-gray-500" data-testid="agents.item.kind">
        {t(KIND_TEXT[kindOf(entry)])}
      </span>
      {entry.label !== null && (
        <span className="break-words text-xs font-normal text-gray-500" data-testid="agents.item.host">
          {t('agents.host', { host: entry.label.host })}
        </span>
      )}
      {entry.remote && (
        <span className="text-xs font-semibold text-red-800" data-testid="agents.item.remote">
          {t('agents.remote')}
        </span>
      )}
      {entry.sessionId !== null && (
        <span
          className="text-xs font-normal text-gray-500"
          data-testid="agents.item.session"
          data-session={entry.sessionId}
        >
          {t('agents.runs.session')}
        </span>
      )}
      {!entry.remote && entry.sessionId === null && entry.ownIdentity && (
        <span className="text-xs font-normal text-gray-500" data-testid="agents.item.runs">
          {t('agents.runs.ownComputer')}
        </span>
      )}
      {entry.heldIdentity && (
        <span className="text-xs font-normal text-gray-500" data-testid="agents.item.held">
          {t('agents.held')}
        </span>
      )}
      {entry.passkeys > 0 && (
        <span className="text-xs font-normal text-gray-500" data-testid="agents.item.passkeys">
          {t('agents.passkeys', { count: String(entry.passkeys) })}
        </span>
      )}
    </span>
  );
}

export function AgentStateLabel({ entry }: { readonly entry: AgentEntry }) {
  const { t } = useI18n();
  return (
    <StateLabel
      label={t(`agents.state.${entry.state}`)}
      tone={STATE_TONE[entry.state]}
      code={entry.state}
      testId="agents.item.state"
    />
  );
}

export function AgentUsed({ entry }: { readonly entry: AgentEntry }) {
  const { t } = useI18n();
  const time = useTime();
  return (
    <span
      title={entry.lastUsedAt === null ? undefined : t('agents.last-used', { time: time.exact(entry.lastUsedAt) })}
      data-testid="agents.item.last-used"
    >
      {entry.lastUsedAt === null ? t('agents.never-used') : time(entry.lastUsedAt)}
    </span>
  );
}

export function AgentCreated({ entry }: { readonly entry: AgentEntry }) {
  const { t } = useI18n();
  const time = useTime();
  return (
    <span title={t('agents.created', { time: time.exact(entry.createdAt) })} data-testid="agents.item.created">
      {time(entry.createdAt)}
    </span>
  );
}

/** The menu of a live agent's row with "Disconnect"; an ended one has nothing left to disconnect. An agent with full
 *  access whose kind a log does not name yet, and which the person did not confirm in this browser, also has "Confirm
 *  full access" (ADR-4749 group C); its dialog confirms it for every agent of the person that waits, so the entry is
 *  gone from all their rows after one confirmation, also where an organization takes the statement later. */
export function AgentMenu(props: { readonly entry: AgentEntry; readonly onDisconnect: (entry: AgentEntry) => void }) {
  const { entry, onDisconnect } = props;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const [confirming, setConfirming] = useState(false);
  const orgs = useStore((state) => state.orgs, app.store);
  const taken = useConfirmations();
  const offered = useMemo(
    () => awaitsFullAccess(app.store, entry, rememberedOf(app)),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- judged again when the logs change or a dialog confirmed
    [app, entry, orgs, taken],
  );
  return (
    <>
      <RowMenu
        name={entry.label === null ? t('agents.unknown') : entry.label.name}
        testId="agents.item.menu"
        items={[
          ...(offered
            ? [
                {
                  id: 'full-access',
                  label: t('agents.full.open'),
                  testId: 'agents.item.full-access',
                  onSelect: () => setConfirming(true),
                },
              ]
            : []),
          {
            id: 'disconnect',
            label: t('agents.disconnect'),
            danger: true,
            testId: 'agents.item.disconnect',
            onSelect: () => onDisconnect(entry),
          },
        ]}
      />
      {confirming && <FullAccessDialog entry={entry} onClose={() => setConfirming(false)} />}
    </>
  );
}
