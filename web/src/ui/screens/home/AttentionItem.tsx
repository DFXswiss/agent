// One entry of the situation view (06-web.md section 4.0), a calm line (ADR-796): the task's title once, as the link
// to the task, and beside it the attention line – the card's one state
// (`AgentStateLine`: "Agent is working", "Result ready – waiting for you", "Question for you", …, with the reason in
// plain words only where it says more; a wait for model quota names when it continues, ADR-081 section 5), how long
// the task is in that state (in the words of the state, the hub's `since_kind`; a relative time, never milliseconds)
// and, while an agent works, the active subagents. Everything else is the entry's detail, closed until it is asked for
// (`TaskEntry`; its control reads "Next step" when the entry has one): the other columns of a task row (workgroup, the
// signed owner, last activity, the ticket fields), the exact time, the next step (the hub's `next_action`,
// `Actions.tsx`, for users who may write in the workgroup), the task's linked pull requests with "Fix
// conflicts" (`PullLine.tsx`, KOR-48), and the agent tree on demand.
//
// A record whose task row is not known yet (a live frame of a new task) loads the row first; a task of a workgroup the
// verified log does not let the user read is never shown (the hub does not send one; this is the second check).
import { memo, useEffect, useState } from 'react';
import { ensureTask } from '../../../core/attention/load';
import { exactTime, relativeTime } from '../../../core/calm/time';
import { parseTime } from '../../../core/encoding/time';
import { localTimeZone } from '../../../core/i18n';
import { type OrgState, WG } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { durationLabel, TaskEntry } from '../tasks/TaskItem';
import { Actions } from './Actions';
import { AgentStateLine } from './AgentStateLine';
import { PullLine } from './PullLine';
import { SessionTree } from './SessionTree';
import '../../../core/i18n/lazy/tasks';

export interface AttentionItemProps {
  readonly org: string;
  readonly id: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
  /** The entry is the content of an item of the calm overview list (the first entries of a landing page), which
   *  frames its items itself; otherwise the content of a row of the shared windowed list, with its own line. */
  readonly plain?: boolean;
}

function Item({ org, id, state, userId, directory, now, plain = false }: AttentionItemProps) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const row = useStore((store) => store.attention.rows[id]!, app.store);
  const task = useStore((store) => store.tasks.tasks[id], app.store);
  // the card's one state (the hub's word); its "since" line and the subagents follow it, never the list the card
  // stands in
  const agent = row.agent_state;
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (task === undefined) void ensureTask(app.tasks, id);
  }, [app, id, task]);
  if (task === undefined)
    return (
      <div
        className={`text-sm text-gray-600 ${plain ? '' : 'border-b border-gray-100 px-2 py-3'}`}
        data-testid="attention.item"
        data-task={id}
        data-loading="true"
      >
        {t('attention.task.loading')}
      </div>
    );
  if (!state.canRead(userId, WG, task.wg_id)) return null;
  const since = parseTime(row.since);
  const action = row.next_action;
  const writer = state.canWriteWg(userId, task.wg_id);
  const assign = state.isAdmin(userId) || (state.private && writer);
  const zone = { locale, timeZone: localTimeZone() };
  const next = writer && action !== null;
  return (
    <TaskEntry
      as="div"
      plain={plain}
      org={org}
      row={task}
      directory={directory}
      now={now}
      workgroup={directory.workgroups.get(task.wg_id) ?? t('tasks.wg.unnamed')}
      testId="attention.item"
      openId="attention.open"
      // the detail holds the next step of an entry that has one: its control says so
      {...(next && { detail: t('attention.item.next') })}
      summary={
        <>
          <AgentStateLine
            attention={row}
            now={now}
            testId="attention.item"
            person={row.reason === 'assigned' ? knownPersonName(t, directory, row.ref_id) : undefined}
          />
          {/* since when, for people (C7): a relative time or a duration, the exact local time in the detail */}
          <span className="text-gray-700" data-testid="attention.item.since">
            {row.since_kind === 'done' || row.since_kind === 'none'
              ? t(`attention.since.${row.since_kind}`, { time: relativeTime(since, { ...zone, now }) })
              : t(`attention.since.${row.since_kind}`, { duration: durationLabel(locale, now - since) })}
          </span>
          {agent === 'working' && row.subagents_total > 0 && (
            <span className="text-gray-700" data-testid="attention.item.subagents" data-active={row.subagents_active}>
              {t('attention.subagents', { active: row.subagents_active, total: row.subagents_total })}
            </span>
          )}
        </>
      }
    >
      <p className="px-2 text-sm text-gray-700" data-testid="attention.item.since.exact">
        {t('attention.item.since', { time: exactTime(since, zone) })}
      </p>
      <PullLine org={org} task={task} writer={writer} untold={row.reason === 'conflict_untold'} />
      {next && (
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
