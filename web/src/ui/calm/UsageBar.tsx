// A share as a bar with its number (ADR-796): the used part of a limit, a quota or a capacity. The bar is a meter
// named by the caller (`role="meter"`, its value text the percentage in the UI locale: "23,5 %"), the number stands
// beside it; the bar shrinks with its cell and never widens it, so a table with a usage column does not overflow.
import { formatPercent } from '../../core/monitoring/units';
import { useI18n } from '../i18n';
import { type Tone, TONE_BAR } from './tone';

export interface UsageBarProps {
  /** The share, 0 … 1 (a value outside is shown as the nearest end, anything that is not a number as 0). */
  readonly share: number;
  /** The accessible name of the meter ("Used of the weekly limit"). */
  readonly label: string;
  readonly tone?: Tone;
  /** The percentage beside the bar (default: shown). */
  readonly number?: boolean;
  readonly testId?: string;
}

export function UsageBar({ share, label, tone = 'neutral', number = true, testId = 'calm.usage' }: UsageBarProps) {
  const { locale } = useI18n();
  const part = Number.isFinite(share) ? Math.min(1, Math.max(0, share)) : 0;
  const text = formatPercent(part, locale);
  return (
    <span className="flex min-w-0 grow basis-24 items-center gap-2" data-testid={testId} data-tone={tone}>
      <span
        role="meter"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(part * 100)}
        aria-valuetext={text}
        className="h-2 min-w-12 flex-1 overflow-hidden rounded bg-gray-200"
        data-testid={`${testId}.bar`}
      >
        <span className={`block h-full ${TONE_BAR[tone]}`} style={{ width: `${Math.round(part * 100)}%` }} />
      </span>
      {number && (
        <span
          className="shrink-0 text-sm tabular-nums text-gray-600"
          aria-hidden="true"
          data-testid={`${testId}.value`}
        >
          {text}
        </span>
      )}
    </span>
  );
}
