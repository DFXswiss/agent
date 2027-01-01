// The one state of a card of the start page (06-web.md section 4.0, `core/attention/agent-state.ts`): the state word
// the hub derives (`agent_state` of the task's attention record: "Agent is working", "Result ready – waiting for you",
// "Question for you", "Starting", "Failed", …) and, only where it says more, the reason in plain words beside it
// ("Failed · The computer is not reachable"); a failed task whose reminders are used up says that as well. The card shows no other state: no ticket status, no task state, no state
// of the main agent. The head of a task and its tab "Details" show the same line (section 5.2b). Without a record (the
// hub derives one for every task; a task the backfill has not reached yet) the line is left out: the client never
// guesses the word.
import { agentDetail } from '../../../core/attention/agent-state';
import { reasonText } from '../../../core/attention/reason-text';
import { localTimeZone } from '../../../core/i18n';
import type { AttentionRow, Category } from '../../../core/store/slices/attention';
import { useI18n } from '../../i18n';

export interface AgentStateLineProps {
  /** The task's attention record, null when none is known. */
  readonly attention: Pick<
    AttentionRow,
    'category' | 'reason' | 'wait_until' | 'agent_state' | 'pulls_unfinished'
  > | null;
  readonly now: number;
  /** The prefix of the test IDs (`<prefix>.state`, `<prefix>.reason`). */
  readonly testId: string;
  /** The name of the person an assigned task waits for ("Waiting for Ada", HOT-53); absent: the generic words. */
  readonly person?: string | undefined;
}

export function AgentStateLine({ attention, now, testId, person }: AgentStateLineProps) {
  const { t, locale } = useI18n();
  if (attention === null) return null;
  const state = attention.agent_state;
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
      data-category={attention.category}
      data-reason={attention.reason}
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
      {attention.pulls_unfinished === true && (
        // beside the failure, since no further session starts by itself (ADR-1517 section 10)
        <>
          {' · '}
          <span className="font-normal" data-testid={`${testId}.pulls`}>
            {t('attention.reason.pulls_unfinished')}
          </span>
        </>
      )}
    </span>
  );
}
