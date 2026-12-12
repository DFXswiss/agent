// The agent a task is pinned to (ADR-1027), on the task page below its placement: "Agent: <program> – <family>, <kind>"
// from the task answer's `combination` (what the hub holds; the client derives nothing). The model of the task has its
// one place on the tab "Details" (`TaskModel`, rule E-61), so this line does not repeat it. Shown while the hub has
// `multi_agent` on, and for a task of another program than Claude Code also when it is off (so such a task never looks
// like a Claude Code task). A task answer without a combination (an older hub) shows nothing.
//
// While the task's main session waits or failed with `combination_unavailable`, a card below says so and what is
// missing (`combination_detail` of the session row, `CombinationUnavailable`): the one place of that explanation on the
// task page - the chat's status line names only the failure. Nothing is tried with another agent, so there is no
// button to switch.
import type { TaskRow } from '../../core/store/slices/tasks';
import {
  CLAUDE_CODE,
  multiAgentOn,
  sessionDetail,
  sessionUnavailable,
  taskCombination,
} from '../../core/tasks/combination';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useAppEnv } from '../shell/context';
import { useCombinationText } from '../composer/AgentChoice';
import { CombinationUnavailable } from './CombinationUnavailable';
import '../../core/i18n/lazy/combination';

export function TaskCombination({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const text = useCombinationText();
  const on = useStore(multiAgentOn, app.store);
  const main = useStore(
    (state) => (row.main_session_id === null ? null : (state.tasks.sessions[row.main_session_id]?.row ?? null)),
    app.store,
  );
  const pinned = taskCombination(row);
  const unavailable = main !== null && sessionUnavailable(main);
  if (pinned === null || (!on && pinned.agent_program === CLAUDE_CODE && !unavailable)) return null;
  const failed = unavailable && main.state === 'failed';
  return (
    <div className="flex flex-col gap-1">
      <span
        className="text-sm text-gray-600"
        data-testid="task.combination"
        data-program={pinned.agent_program}
        data-family={pinned.provider_family}
        data-kind={pinned.access_kind}
      >
        {`${t('combination.task.label')}: ${text.triple(pinned)}`}
      </span>
      {unavailable && (
        <div
          role={failed ? 'alert' : 'status'}
          className={`rounded border p-3 text-sm ${
            failed ? 'border-red-200 bg-red-50 text-red-900' : 'border-amber-300 bg-amber-50 text-amber-900'
          }`}
          data-testid="task.combination.unavailable"
          data-state={failed ? 'failed' : 'waiting'}
        >
          <p className="font-semibold">
            {t(failed ? 'combination.unavailable.title' : 'combination.unavailable.waiting')}
          </p>
          <CombinationUnavailable detail={sessionDetail(main)} testId="task.combination.unavailable.detail" />
        </div>
      )}
    </div>
  );
}
