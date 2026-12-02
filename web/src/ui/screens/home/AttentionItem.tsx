// One entry of the situation view (06-web.md section 4.0): the row building block of the task lists (`TaskItem`:
// title, workgroup, the signed owner, last activity) extended by the attention line – the card's one state
// (`AgentStateLine`: "Agent is working", "Result ready – waiting for you", "Question for you", …, with the reason in
// plain words only where it says more; a wait for model quota names when it continues, ADR-081 section 5), how long
// the task is in that state (in the words of the state, `SINCE`), while an agent works the active subagents – the
// next step (`Actions.tsx`, for users who may write in the workgroup), the task's linked pull requests with "Fix
// conflicts" (`PullLine.tsx`, KOR-48), "Open task", and the agent tree on demand.
//
// A record whose task row is not known yet (a live frame of a new task) loads the row first; a task of a workgroup the
// verified log does not let the user read is never shown (the hub does not send one; this is the second check).
import { memo, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { SINCE } from '../../../core/attention/agent-state';
import { ensureTask } from '../../../core/attention/load';
import { actionOf } from '../../../core/attention/view';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, localTimeZone } from '../../../core/i18n';
import { type OrgState, WG } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { taskPlacement } from '../../../core/tasks/placement';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { durationLabel, TaskEntry } from '../tasks/TaskItem';
import { Actions } from './Actions';
import { AgentStateLine, useAgentState } from './AgentStateLine';
import { PullLine } from './PullLine';
import { SessionTree } from './SessionTree';

export interface AttentionItemProps {
  readonly org: string;
  readonly id: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
}

function Item({ org, id, state, userId, directory, now }: AttentionItemProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const row = useStore((store) => store.attention.rows[id]!, app.store);
  const task = useStore((store) => store.tasks.tasks[id], app.store);
  // the card's one state; its "since" line and the subagents follow it, never the list the card stands in
  const agent = useAgentState(row, task);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (task === undefined) void ensureTask(app.tasks, id);
  }, [app, id, task]);
  if (task === undefined)
    return (
      <li
        className="border-b border-gray-100 px-2 py-3 text-sm text-gray-600"
        data-testid="attention.item"
        data-task={id}
        data-loading="true"
      >
        {t('attention.task.loading')}
      </li>
    );
  if (!state.canRead(userId, WG, task.wg_id)) return null;
  const since = parseTime(row.since);
  const action = actionOf(row, taskPlacement(task) !== null);
  const writer = state.canWriteWg(userId, task.wg_id);
  const assign = state.isAdmin(userId) || (state.private && writer);
  const target = `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(id)}`;
  return (
    <TaskEntry
      org={org}
      row={task}
      directory={directory}
      now={now}
      workgroup={directory.workgroups.get(task.wg_id) ?? t('tasks.wg.unnamed')}
      testId="attention.item"
      dedupeAutomaticAgentName
    >
      <div className="flex flex-col gap-1 px-2 pb-2 text-sm sm:flex-row sm:flex-wrap sm:items-center sm:gap-x-3">
        <AgentStateLine
          attention={row}
          task={task}
          now={now}
          testId="attention.item"
          person={row.reason === 'assigned' ? knownPersonName(t, directory, row.ref_id) : undefined}
        />
        <span className="text-gray-700" data-testid="attention.item.since">
          {SINCE[agent] === 'done' || SINCE[agent] === 'none'
            ? t(`attention.since.${SINCE[agent]}`, {
                time: formatEventTime(since, { locale, timeZone: localTimeZone(), now }),
              })
            : t(`attention.since.${SINCE[agent]}`, { duration: durationLabel(locale, now - since) })}
        </span>
        {agent === 'working' && row.subagents_total > 0 && (
          <span className="text-gray-700" data-testid="attention.item.subagents" data-active={row.subagents_active}>
            {t('attention.subagents', { active: row.subagents_active, total: row.subagents_total })}
          </span>
        )}
      </div>
      <PullLine org={org} task={task} writer={writer} />
      {writer && action !== null && (
        <Actions
          key={row.seq}
          org={org}
          task={task}
          row={row}
          action={action}
          assign={assign}
          owner={task.owner_id === userId}
        />
      )}
      <div className="flex flex-wrap gap-2 px-2 pb-2">
        <Link
          className="flex min-h-11 items-center rounded border border-gray-300 px-4"
          to={target}
          data-testid="attention.open"
        >
          {t('attention.open')}
        </Link>
        <button
          type="button"
          className="min-h-11 rounded px-3 text-blue-800 underline"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          data-testid="attention.item.toggle"
        >
          {open ? t('attention.toggle.hide') : t('attention.toggle.show')}
        </button>
      </div>
      {open && <SessionTree row={task} subagents={row.subagents_total} orgName={directory.orgName} />}
    </TaskEntry>
  );
}

/** An entry renders again only when its own props change (the window of a long group stays cheap). */
export const AttentionItem = memo(Item);
