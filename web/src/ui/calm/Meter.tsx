// The meter of the DFX Work design (06-web.md section 12.3a, "Meter"): a 96 px track, 4 px high with radius 2, filled
// at least 2 px while the value is above 0; the fill is the primary colour, the warning colour from 80 % and the accent
// at 100 %. The figure stands on the same line in the quiet monospace: "62 %", or "18 / 64" with a unit, whose word is
// only in the accessible name. A meter of what is still free (`free`) fills with the free share: its fill warns from
// 20 % free down, the same limit read from the other side, and the page writes its figure ("38% free"). At 0 % free that
// bar is empty, so there the figure itself is red: the warning shows without a bar that claims something is left.
import { formatNumber } from '../../core/i18n';
import { useI18n } from '../i18n';
import { TONE_TEXT } from './tone';

const TRACK = 96;

export interface MeterProps {
  readonly value: number;
  readonly max: number;
  /** The word of the figure "18 / 64" (accessible name only); absent: the figure is a percentage. */
  readonly unit?: string;
  /** What the figure measures, read before it ("Share of Ada: 62 %"), where its row does not say it. */
  readonly label?: string;
  /** `value` is what is still free of `max`, and this is its figure as the page writes it ("38% free"). */
  readonly free?: string;
  readonly testId?: string;
}

/** The width of the fill in px and its tone for `value` of `max` (module comment); `free`: `value` is what is free. */
export function meterFill(
  value: number,
  max: number,
  free = false,
): { readonly px: number; readonly tone: 'ok' | 'warn' | 'full' } {
  const v = Number.isFinite(value) ? value : 0;
  const m = Number.isFinite(max) ? max : 0;
  const pct = Math.min(100, Math.max(0, m > 0 ? (v / m) * 100 : v > 0 ? 100 : 0));
  const px = v > 0 ? Math.min(TRACK, Math.max(2, Math.round((TRACK * pct) / 100))) : 0;
  const used = free ? 100 - pct : pct;
  return { px, tone: used >= 100 ? 'full' : used >= 80 ? 'warn' : 'ok' };
}

const FILL = { ok: 'bg-blue-700', warn: 'bg-amber-500', full: 'bg-red-700' } as const;

export function Meter({ value, max, unit, label, free, testId = 'calm.meter' }: MeterProps) {
  const { locale } = useI18n();
  const { px, tone } = meterFill(value, max, free !== undefined);
  const pct = max > 0 ? Math.round((Math.max(0, value) / max) * 100) : value > 0 ? 100 : 0;
  const text =
    free ??
    (unit === undefined ? `${Math.min(100, pct)} %` : `${formatNumber(value, locale)} / ${formatNumber(max, locale)}`);
  return (
    <span
      role="img"
      aria-label={`${label === undefined ? '' : `${label}: `}${unit === undefined ? text : `${text} ${unit}`}`}
      className="inline-flex max-w-full items-center gap-2 align-middle"
      data-testid={testId}
      data-tone={tone}
    >
      <span className="h-1 w-24 shrink-0 overflow-hidden rounded-sm bg-gray-100">
        <span className={`block h-1 rounded-sm ${FILL[tone]}`} style={{ width: `${px}px` }} />
      </span>
      <span
        className={`whitespace-nowrap font-mono text-[11px] leading-4 ${free !== undefined && tone === 'full' ? TONE_TEXT.bad : 'text-gray-500'}`}
        aria-hidden="true"
      >
        {text}
      </span>
    </span>
  );
}
