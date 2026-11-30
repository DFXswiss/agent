import type { DesignTone } from './Ring';

export interface MeterProps {
  readonly value: number;
  readonly label: string;
  readonly tone: DesignTone;
}

/** A bounded, accessible DFX Work meter. */
export function Meter({ value, label, tone }: MeterProps) {
  const shown = Math.min(1, Math.max(0, value));
  const percent = Math.round(shown * 100);
  return (
    <span
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
      aria-label={label}
      className="dw-meter"
      data-tone={tone}
      data-testid="design.meter"
    >
      <span className="dw-track">
        <span className="dw-value" style={{ width: `${percent}%` }} />
      </span>
    </span>
  );
}
