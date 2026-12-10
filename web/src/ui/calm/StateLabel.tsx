// A state in words (ADR-796): the word the calling screen read from its own catalog, with a dot in the status colour
// of its tone in front of it – the look of the status marks of the task list. The block never shows the code of a
// state; a caller may pass it for tests and guards, where it becomes `data-state` only.
import { type Tone, TONE_DOT } from './tone';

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
      className="inline-flex items-center gap-2 whitespace-nowrap text-sm font-medium text-gray-900"
      data-testid={testId}
      data-tone={tone}
      data-state={code}
    >
      <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${TONE_DOT[tone]}`} aria-hidden="true" />
      {label}
    </span>
  );
}
