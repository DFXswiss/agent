// The meter of the DFX Work design (06-web.md section 12.3a, "Meter"): a 96 px track, 4 px high with radius 2, filled
// at least 2 px while the value is above 0; the fill is the primary colour, the warning colour from 80 % and the accent
// at 100 %. The figure stands on the same line in the quiet monospace: "62 %", or "18 / 64" with a unit, whose word is
// only in the accessible name.
import { formatNumber } from '../../core/i18n';
import { useI18n } from '../i18n';

const TRACK = 96;

export interface MeterProps {
  readonly value: number;
  readonly max: number;
  /** The word of the figure "18 / 64" (accessible name only); absent: the figure is a percentage. */
  readonly unit?: string;
  /** What the figure measures, read before it ("Share of Ada: 62 %"), where its row does not say it. */
  readonly label?: string;
  readonly testId?: string;
}

/** The width of the fill in px and its tone for `value` of `max` (module comment). */
export function meterFill(value: number, max: number): { readonly px: number; readonly tone: 'ok' | 'warn' | 'full' } {
  const v = Number.isFinite(value) ? value : 0;
  const m = Number.isFinite(max) ? max : 0;
  const pct = Math.min(100, Math.max(0, m > 0 ? (v / m) * 100 : v > 0 ? 100 : 0));
  const px = v > 0 ? Math.min(TRACK, Math.max(2, Math.round((TRACK * pct) / 100))) : 0;
  return { px, tone: pct >= 100 ? 'full' : pct >= 80 ? 'warn' : 'ok' };
}

const FILL = { ok: 'bg-blue-700', warn: 'bg-amber-500', full: 'bg-red-700' } as const;

export function Meter({ value, max, unit, label, testId = 'calm.meter' }: MeterProps) {
  const { locale } = useI18n();
  const { px, tone } = meterFill(value, max);
  const pct = max > 0 ? Math.round((Math.max(0, value) / max) * 100) : value > 0 ? 100 : 0;
  const text =
    unit === undefined ? `${Math.min(100, pct)} %` : `${formatNumber(value, locale)} / ${formatNumber(max, locale)}`;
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
      <span className="whitespace-nowrap font-mono text-[11px] leading-4 text-gray-500" aria-hidden="true">
        {text}
      </span>
    </span>
  );
}
