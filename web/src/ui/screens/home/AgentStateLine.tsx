// The one state of a card of the start page (06-web.md section 4.0, `core/attention/agent-state.ts`): the state word
// ("Agent is working", "Result ready – waiting for you", "Question for you", "Starting", "Failed", …) and, only where
// it says more, the reason in plain words beside it ("Failed · The computer is not reachable"). The card shows no
// other state: no ticket status, no task state, no state of the main agent. The head of a task and its tab "Details"
// show the same line (section 5.2b).
import { type AgentState, agentDetail, agentState } from '../../../core/attention/agent-state';
import { reasonText } from '../../../core/attention/reason-text';
import { localTimeZone } from '../../../core/i18n';
import type { AttentionRow, Category } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

export interface AgentStateLineProps {
  /** The task's attention record, null when none is known. */
  readonly attention: Pick<AttentionRow, 'category' | 'reason' | 'wait_until'> | null;
  readonly task: TaskRow;
  readonly now: number;
  /** The prefix of the test IDs (`<prefix>.state`, `<prefix>.reason`). */
  readonly testId: string;
  /** The name of the person an assigned task waits for ("Waiting for Ada", HOT-53); absent: the generic words. */
  readonly person?: string | undefined;
}

/** The one state of `task` (null while its row is not loaded) with its record and the state of its main session. */
export function useAgentState(
  attention: AgentStateLineProps['attention'],
  task: TaskRow | null | undefined,
): AgentState {
  const { app } = useAppEnv();
  const main = task?.main_session_id ?? null;
  const session = useStore(
    (store) => (main === null ? null : (store.tasks.sessions[main]?.row.state ?? null)),
    app.store,
  );
  return agentState({ attention, task: task ?? null, session });
}

export function AgentStateLine({ attention, task, now, testId, person }: AgentStateLineProps) {
  const { t, locale } = useI18n();
  const state = useAgentState(attention, task);
  const detail = agentDetail(attention, state)
    ? // an older hub's `working/quota_wait` reads like `blocked/quota_wait`: the words with the time it continues
      reasonText((attention.reason === 'quota_wait' ? 'blocked' : attention.category) as Category, attention, {
        locale,
        timeZone: localTimeZone(),
        now,
      })
    : null;
  return (
    <span
      className="font-medium"
      data-testid={`${testId}.state`}
      data-state={state}
      data-category={attention?.category ?? ''}
      data-reason={attention?.reason ?? ''}
    >
      {state === 'assigned' && person !== undefined
        ? t('attention.state.assigned.name', { name: person })
        : t(`attention.state.${state}`)}
      {detail !== null && (
        <>
          {' · '}
          <span className="font-normal" data-testid={`${testId}.reason`}>
            {t(detail.key, detail.params)}
          </span>
        </>
      )}
    </span>
  );
}
