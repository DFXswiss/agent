// The parts of the task's agent that the DFX Work design keeps out of the page's head (the prototype's `pages/task.js`:
// the head is the title, one sub-line and the state ring with the menu): they stand in the card "Agent" of the tab
// "Details" (`task-tabs/details/AgentCard.tsx`) - the main agent's name and handle with "Rename" (`TaskAgent`, ADR-095),
// the hub's state line of the task (`AgentStateLine`, 06-web.md section 4.0), where its main session runs (device and
// VM, ADR-075 section 6), the agent combination it is pinned to (ADR-1027), its GitHub identity (ADR-078), its rights
// profile and its working modes (ADR-098) - and the runtime of the task (KOR-40), a figure of the card "Activity".
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory } from '../../../core/tasks/directory';
import { taskAction } from '../../../core/tasks/details';
import { formatDuration } from '../../../core/monitoring/units';
import { runtimeRuns, runtimeSeconds } from '../../../core/sessions/runtime';
import { sessionVm } from '../../../core/tasks/placement';
import { TaskCombination } from '../../combination/TaskCombination';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { placementText, RUNTIME_TICK_MS } from '../../task-tabs/sessions/SessionsTab';
import { useDeviceNames } from '../devices/labels';
import { AgentStateLine } from '../home/AgentStateLine';
import { TaskAgent } from './TaskAgent';
import { TaskIdentity } from './TaskIdentity';
import { TaskModes } from './TaskModes';
import { TaskProfile } from './TaskProfile';
import '../../../core/i18n/lazy/tasks';

/** Where the task's main session runs (nothing before it has a device). */
export function TaskPlacement({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const name = useDeviceNames([row.org_id]);
  const session = useStore(
    (state) => (row.main_session_id === null ? null : (state.tasks.sessions[row.main_session_id]?.row ?? null)),
    app.store,
  );
  if (session?.device_id == null) return null;
  const vm = sessionVm(session);
  return (
    <span
      className="text-sm text-gray-600"
      data-testid="task.placement"
      data-device={session.device_id}
      data-vm={vm ?? ''}
    >
      {t('task.sessions.device', { device: placementText(name(session.device_id), vm) })}
    </span>
  );
}

/** The runtime of the task the hub serves (KOR-40; from its creation to its close); its clock runs while it is open. */
export function useTaskRuntime(row: TaskRow): string | null {
  const now = useNow(runtimeRuns(row), RUNTIME_TICK_MS);
  const seconds = runtimeSeconds(row, now);
  return seconds === null ? null : formatDuration(seconds);
}

/** The agent of the task: its name with "Rename", the hub's state line and where it runs (module comment). */
export function TaskAgentLines({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const now = useNow(false);
  const record = useStore((store) => store.attention.rows[row.task_id] ?? null, app.store);
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="task.agent-lines">
      <TaskAgent row={row} writer={writer && taskAction(row, 'rename_agent')} />
      {/* the one state of the task in the words of the start page (06-web.md section 4.0) */}
      <span className="text-sm text-gray-600" data-testid="task.state" data-state={row.state}>
        <span data-testid="task.details.agent" data-state={record?.agent_state}>
          <AgentStateLine attention={record} now={now} testId="task.details.agent" />
        </span>
      </span>
      <TaskPlacement row={row} />
      <TaskCombination row={row} />
    </div>
  );
}

/** What the agent of the task is set to: its GitHub identity, rights profile and working modes. */
export function TaskAgentSettings({
  row,
  writer,
  directory,
}: {
  readonly row: TaskRow;
  readonly writer: boolean;
  readonly directory: Directory;
}) {
  // each one a part of the card "Agent" with its title and its "Change"
  return (
    <>
      <TaskIdentity row={row} writer={writer && taskAction(row, 'set_identity')} orgName={directory.orgName} />
      <TaskProfile row={row} writer={writer} />
      <TaskModes row={row} writer={writer && taskAction(row, 'set_modes')} directory={directory} />
    </>
  );
}
