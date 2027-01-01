// The parts of the task's agent that the DFX Work design keeps out of the page's head (the prototype's `pages/task.js`:
// the head is the title, one sub-line and the state ring with the menu): they stand in the card "Agent" of the tab
// "Details" (`task-tabs/details/AgentCard.tsx`) - the main agent's name and handle with "Rename" (`TaskAgent`, ADR-095),
// the hub's state line of the task (`AgentStateLine`, 06-web.md section 4.0), where its main session runs (device and
// VM, ADR-075 section 6), the agent combination it is pinned to (ADR-1027), its GitHub identity (ADR-078), its rights
// profile and its working modes (ADR-098) - and the runtime of the task (KOR-40), a figure of the card "Activity".
import { REASONS } from '../../../core/attention/view';
import { parseTime } from '../../../core/encoding/time';
import type { AttentionRow, Category } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { Directory } from '../../../core/tasks/directory';
import { taskAction } from '../../../core/tasks/details';
import { formatDuration } from '../../../core/monitoring/units';
import { runtimeRuns, runtimeSeconds } from '../../../core/sessions/runtime';
import { sessionVm } from '../../../core/tasks/placement';
import { Info, InfoRow } from '../../calm/Info';
import { TaskCombination } from '../../combination/TaskCombination';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { placementText, RUNTIME_TICK_MS } from '../../task-tabs/sessions/SessionsTab';
import { useDeviceNames } from '../devices/labels';
import { AgentSince } from '../home/AgentSince';
import { AgentStateLine } from '../home/AgentStateLine';
import { durationLabel } from '../tasks/TaskItem';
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

/** How often the time a task has stood still is shown anew. */
const STAND_TICK_MS = 60_000;

/** Why an open task no agent works on stands still, beside its state line (ADR-4783): since when it waits this way
 *  (the beginning of the reason the record names, also of one a person has to act on after another one), since when
 *  nothing of it has worked at all where that is another time, and what the hub does next - all as the hub stored them.
 *  A task that only waits is never said to run, and one of which nobody knows whether something runs (a silent device)
 *  is never said to stand: the page says since when no work is known. A reason this page has no words for is named as
 *  unknown, never left out. */
function TaskStandstill({ record, now }: { readonly record: AttentionRow; readonly now: number }) {
  const { t, locale } = useI18n();
  const next = record.hub_next;
  if (next === undefined || next === null || next === 'works') return null;
  const known = REASONS[record.category as Category].includes(record.reason);
  const stands = record.stands_since ?? null;
  const unknown = next === 'unknown';
  const runs = record.since_kind === 'working'; // the words of this line would say that it runs
  const silent = stands ?? record.since; // since when nobody knows of any work
  return (
    <div className="flex flex-col text-sm text-gray-600">
      {!known && <span data-testid="task.details.agent.reason-unknown">{t('attention.reason.unknown')}</span>}
      {(!runs || (stands === null && !unknown)) && (
        <AgentSince attention={record} now={now} testId="task.details.agent.since" />
      )}
      {unknown && (
        <span data-testid="task.details.agent.stands">
          {t('attention.stands.unknown', { duration: durationLabel(locale, now - parseTime(silent)) })}
        </span>
      )}
      {!unknown && stands !== null && (runs || stands !== record.since) && (
        <span data-testid="task.details.agent.stands">
          {t('attention.stands', { duration: durationLabel(locale, now - parseTime(stands)) })}
        </span>
      )}
      <InfoRow
        info={
          next === 'nothing' && (
            <Info topic={t('attention.next.nothing')} testId="task.details.agent.next.info">
              {t('attention.next.nothing.info')}
            </Info>
          )
        }
      >
        <span data-testid="task.details.agent.next" data-next={next}>
          {t(`attention.next.${next}`)}
        </span>
      </InfoRow>
    </div>
  );
}

/** The agent of the task: its name with "Rename", the hub's state line and where it runs (module comment). */
export function TaskAgentLines({ row, writer }: { readonly row: TaskRow; readonly writer: boolean }) {
  const { app } = useAppEnv();
  const now = useNow(true, STAND_TICK_MS);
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
      {record !== null && <TaskStandstill record={record} now={now} />}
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
