// A state in words (ADR-796): a badge with the word the calling screen read from its own catalog and a dot in the
// tone of the state. The block never shows the code of a state; a caller may pass it for tests and guards, where it
// becomes `data-state` only.
import { type Tone, TONE_BADGE, TONE_DOT } from './tone';

export interface StateLabelProps {
  /** The state in words, from the catalog of the calling screen. */
  readonly label: string;
  readonly tone?: Tone;
  /** The code of the state: never shown, `data-state` of the badge. */
  readonly code?: string;
  readonly testId?: string;
}

export function StateLabel({ label, tone = 'neutral', code, testId = 'calm.state' }: StateLabelProps) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium ${TONE_BADGE[tone]}`}
      data-testid={testId}
      data-tone={tone}
      data-state={code}
    >
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[tone]}`} aria-hidden="true" />
      {label}
    </span>
  );
}
