// The agent a task is pinned to (ADR-1027), on the task page below its placement: "Agent: <program> – <family>, <kind>"
// and the model inside the family, from the task answer's `combination` (what the hub holds; the client derives
// nothing). Shown while the hub has `multi_agent` on, and for a task of another program than Claude Code also when it
// is off (so such a task never looks like a Claude Code task). A task answer without a combination (an older hub)
// shows nothing.
//
// When the task's main session failed with `combination_unavailable`, a card below says that the agent cannot run and
// what is missing (`CombinationUnavailable`); nothing is tried with another agent, so there is no button to switch.
import type { TaskRow } from '../../core/store/slices/tasks';
import {
  CLAUDE_CODE,
  COMBINATION_UNAVAILABLE,
  sessionDetail,
  taskCombination,
  multiAgentOn,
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
  const failed = main !== null && main.state === 'failed' && main.state_reason === COMBINATION_UNAVAILABLE;
  if (pinned === null || (!on && pinned.agent_program === CLAUDE_CODE && !failed)) return null;
  return (
    <div className="flex flex-col gap-1">
      <span
        className="text-sm text-gray-600"
        data-testid="task.combination"
        data-program={pinned.agent_program}
        data-family={pinned.provider_family}
        data-kind={pinned.access_kind}
      >
        {`${t('combination.task.label')}: ${text.triple(pinned)} · `}
        <span data-testid="task.combination.model">
          {pinned.model_id === null
            ? t('combination.task.model.default')
            : t('combination.task.model', { model: pinned.model_id })}
        </span>
      </span>
      {failed && (
        <div
          role="alert"
          className="rounded border border-red-200 bg-red-50 p-3 text-sm text-red-900"
          data-testid="task.combination.unavailable"
        >
          <p className="font-semibold">{t('combination.unavailable.title')}</p>
          <CombinationUnavailable detail={sessionDetail(main)} testId="task.combination.unavailable.detail" />
        </div>
      )}
    </div>
  );
}
