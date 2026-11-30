export type DesignTone = 'ok' | 'warn' | 'bad' | 'idle' | 'primary';

export interface RingProps {
  readonly tone: DesignTone;
  readonly value: number;
  readonly label?: string;
  readonly meta?: string;
}

/** The compact DFX Work status ring. */
export function Ring({ tone, value, label, meta }: RingProps) {
  const shown = Math.min(1, Math.max(0, value));
  return (
    <span className="dw-ring" data-tone={tone} data-testid="design.ring">
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <circle className="dw-track" cx="8" cy="8" r="6" pathLength="1" />
        <circle className="dw-arc" cx="8" cy="8" r="6" pathLength="1" strokeDasharray={`${shown} 1`} />
      </svg>
      {label !== undefined && <span className="dw-label">{label}</span>}
      {meta !== undefined && <span className="dw-meta">{meta}</span>}
    </span>
  );
}
