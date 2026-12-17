import type { AttentionRow } from '../../../core/store/slices/attention';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { useI18n } from '../../i18n';

const RING = 'h-4 w-4 shrink-0';

/** The fixed visual mark for the situation the hub names on a task. The disc of a closed task, its check and the
 *  track of a running one are tokens of the theme (`theme/tokens.ts`); the status colours are the same in both. */
function SituationIcon({ situation }: { readonly situation: AttentionRow['situation'] }) {
  if (situation === null) {
    return (
      <svg className={RING} viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="7" className="fill-theme-mark-closed" />
        <path
          d="m4.5 8 2.2 2.2 4.8-5"
          fill="none"
          className="stroke-theme-mark-closed-check"
          strokeWidth="1.7"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  if (situation === 'stuck') {
    return (
      <svg className={RING} viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="7" fill="#dc2626" />
        <path d="m5.2 5.2 5.6 5.6m0-5.6-5.6 5.6" fill="none" stroke="white" strokeWidth="1.7" strokeLinecap="round" />
      </svg>
    );
  }
  if (situation === 'result') {
    return (
      <svg className={RING} viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="6" fill="none" stroke="#16a34a" strokeWidth="2" />
        <path
          d="m4.8 8 2 2 4.4-4.5"
          fill="none"
          stroke="#16a34a"
          strokeWidth="1.7"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </svg>
    );
  }
  if (situation === 'paused' || situation === 'todo') {
    return (
      <svg className={RING} viewBox="0 0 16 16" aria-hidden="true">
        <circle cx="8" cy="8" r="6" fill="none" stroke="#8d98aa" strokeWidth="2" strokeDasharray="2 2" />
      </svg>
    );
  }
  const waiting = situation === 'answer' || situation === 'person' || situation === 'merge' || situation === 'decision';
  return (
    <svg className={RING} viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="6" fill="none" className="stroke-gray-200" strokeWidth="2" />
      <circle
        cx="8"
        cy="8"
        r="6"
        fill="none"
        stroke={waiting ? '#eab308' : '#1e6ef7'}
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={waiting ? '18.85 37.7' : '9.42 37.7'}
        transform="rotate(-90 8 8)"
      />
      {waiting && <circle cx="8" cy="2" r="1.5" fill="#eab308" />}
    </svg>
  );
}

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
  const text =
    attention === undefined
      ? t('attention.loading')
      : situation === null
        ? t('attention.state.closed')
        : t(`attention.overview.${situation}`);
  return (
    <span
      className={`${
        label === undefined
          ? 'inline-flex'
          : 'flex min-w-0 text-right before:mr-auto before:shrink-0 before:text-left before:text-xs before:font-normal before:text-gray-600 before:content-[attr(data-label)] md:inline-flex md:text-left md:before:content-none'
      } min-h-11 items-center gap-2 text-sm font-medium text-gray-900`}
      data-testid={testId}
      data-state={row.state}
      data-agent={attention?.agent_state ?? ''}
      data-situation={attention === undefined ? '' : (situation ?? 'closed')}
      data-label={label}
      aria-label={label === undefined ? undefined : `${label}: ${text}`}
    >
      {attention !== undefined && <SituationIcon situation={situation ?? null} />}
      {text}
    </span>
  );
}
