import type { AttentionRow } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';
import { RingIcon, taskStatus } from '../../work/StatusRing';

/** The status of a task in a row or card of a task list: the ring and the word of the design's five states
 *  (`ui/work/StatusRing.tsx`), read from what the hub names on the task's attention record. The hub's situation stays
 *  on the element (`data-situation`) for the lists that group by it. */
export function StatusMark({
  row,
  attention,
  testId,
  label,
}: {
  readonly row: Pick<TaskRow, 'state'>;
  readonly attention: AttentionRow | undefined;
  readonly testId?: string;
  /** The phone-card column label; absent outside the overview list. */
  readonly label?: string;
}) {
  const { t } = useI18n();
  const situation = attention?.situation;
  const status = taskStatus(attention);
  const text = status === null ? t('attention.loading') : t(`attention.ring.${status}`);
  return (
    <span
      className={`${
        label === undefined
          ? 'inline-flex'
          : 'flex min-w-0 text-right before:mr-auto before:shrink-0 before:text-left before:text-xs before:font-normal before:text-gray-600 before:content-[attr(data-label)] md:inline-flex md:text-left md:before:content-none'
      } min-h-11 items-center gap-2 whitespace-nowrap text-sm font-medium text-gray-900`}
      data-testid={testId}
      data-state={row.state}
      data-agent={attention?.agent_state ?? ''}
      data-situation={attention === undefined ? '' : (situation ?? 'closed')}
      data-status={status ?? ''}
      data-label={label}
      aria-label={label === undefined ? undefined : `${label}: ${text}`}
    >
      {status !== null && <RingIcon status={status} />}
      {text}
    </span>
  );
}
