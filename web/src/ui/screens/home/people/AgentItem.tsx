// One main agent of a person (06-web.md section 4.0a, ADR-095 sections 5 and 6), a calm line (`TaskEntry`, ADR-796):
// the task's title once, as the link to the task, with the card's one state (`AgentStateLine`, section 4.0: the hub's
// word; none while the hub has no record of the task) and the agent's role beside it. Its detail, closed until it is
// asked for: the other columns of a task row (the agent's handle and given name, workgroup, owner, last activity), the
// GitHub identity the agent acts as ("Automatic" without a choice), its active and total subagents, "Rename" for
// writers of the workgroup and the agent tree on demand.
import { memo, useState } from 'react';
import { selectAgentAttention } from '../../../../core/agents/people';
import { type OrgState, WG } from '../../../../core/log/state';
import type { Directory } from '../../../../core/tasks/directory';
import { RenameAgent } from '../../../agents/AgentName';
import { RoleBadge } from '../../../profiles/RoleBadge';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { IdentityName } from '../../../settings/sections/github/identities';
import { useAppEnv } from '../../../shell/context';
import { TaskEntry } from '../../tasks/TaskItem';
import { AgentStateLine } from '../AgentStateLine';
import { SessionTree } from '../SessionTree';
import '../../../../core/i18n/lazy/tasks';

const IDS = { root: 'agents.item.agent', name: 'agents.item.name', handle: 'agents.item.handle' };

export interface AgentItemProps {
  readonly org: string;
  readonly id: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
}

function Item({ org, id, state, userId, directory, now }: AgentItemProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useStore((store) => store.tasks.tasks[id]!, app.store);
  const attention = useStore((store) => selectAgentAttention(id)(store), app.store);
  const [open, setOpen] = useState(false);
  // a task of a workgroup the verified log does not let the user read is never shown (the hub does not send one)
  if (!state.canRead(userId, WG, task.wg_id)) return null;
  const writer = state.canWriteWg(userId, task.wg_id);
  const identity = task.github_identity ?? null;
  return (
    <TaskEntry
      org={org}
      row={task}
      directory={directory}
      now={now}
      workgroup={directory.workgroups.get(task.wg_id) ?? t('tasks.wg.unnamed')}
      testId="agents.item"
      openId="agents.item.open"
      agentIds={IDS}
      summary={
        <>
          <AgentStateLine attention={attention} now={now} testId="agents.item" />
          {/* the role of the main agent is the rights profile of its task (ADR-094 section 1) */}
          <RoleBadge profile={task.agent_profile} />
        </>
      }
    >
      <div className="flex flex-col gap-1 px-2 pb-2 text-sm sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-3">
        <span className="text-gray-700" data-testid="agents.item.identity" data-identity={identity ?? ''}>
          {'GitHub: '}
          {identity === null ? (
            t('mainagent.item.identity.automatic')
          ) : (
            <IdentityName id={identity} orgName={directory.orgName} />
          )}
        </span>
        {attention !== null && (
          <span
            className="text-gray-700"
            data-testid="agents.item.subagents"
            data-active={attention.subagents_active}
            data-total={attention.subagents_total}
          >
            {t('attention.subagents', { active: attention.subagents_active, total: attention.subagents_total })}
          </span>
        )}
      </div>
      <div className="flex flex-wrap gap-2 px-2 pb-2">
        <button
          type="button"
          className="min-h-11 rounded px-3 text-blue-800 underline"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          data-testid="agents.item.toggle"
        >
          {open ? t('attention.toggle.hide') : t('attention.toggle.show')}
        </button>
        {writer && <RenameAgent row={task} prefix="agents.item.rename" />}
      </div>
      {open && <SessionTree row={task} subagents={attention?.subagents_total ?? 0} orgName={directory.orgName} />}
    </TaskEntry>
  );
}

/** An agent renders again only when its own props change (the window of a long list stays cheap). */
export const AgentItem = memo(Item);
