// A state in words (ADR-796): the word the calling screen read from its own catalog, with a dot in the status colour
// of its tone in front of it – the look of the status marks of the task list. The block never shows the code of a
// state; a caller may pass it for tests and guards, where it becomes `data-state` only.
//
// The lozenge of work management (ADR-906 section 10; `ui/work/Lozenge.tsx`, WM-06) is this block with `fill`: the
// word on a surface in the colour of a status category, without the dot, in the theme's tokens of that category.
import { type Tone, TONE_DOT } from './tone';

/** The categories a lozenge is filled with: the status codes of a task (ADR-906 section 1). */
export type Fill = 'todo' | 'inProgress' | 'completed';

const FILL: Readonly<Record<Fill, string>> = {
  todo: 'bg-theme-work-todo-surface text-theme-work-todo-text',
  inProgress: 'bg-theme-work-progress-surface text-theme-work-progress-text',
  completed: 'bg-theme-work-done-surface text-theme-work-done-text',
};

export interface StateLabelProps {
  /** The state in words, from the catalog of the calling screen. */
  readonly label: string;
  readonly tone?: Tone;
  /** The code of the state: never shown, `data-state` of the badge. */
  readonly code?: string;
  readonly testId?: string;
  /** A lozenge: the word on the surface of this category instead of the dot of the tone (module comment). */
  readonly fill?: Fill;
  /** Words read before the label by a screen reader only (a lozenge: "Status:"), where the place does not say it. */
  readonly spoken?: string;
  /** A label that may be wider than its place (a sentence, a state in a narrow row): it wraps within its line instead,
   *  so it never makes a phone's page scroll sideways (06-web.md section 12.3c, C12). */
  readonly wrap?: boolean;
}

export function StateLabel({
  label,
  tone = 'neutral',
  code,
  testId = 'calm.state',
  fill,
  spoken,
  wrap = false,
}: StateLabelProps) {
  if (fill !== undefined) {
    return (
      <span
        className={`inline-flex max-w-full items-center rounded px-1.5 text-xs font-semibold uppercase leading-5 tracking-wide [overflow-wrap:anywhere] ${FILL[fill]}`}
        data-testid={testId}
        data-fill={fill}
        data-state={code}
      >
        {spoken !== undefined && <span className="sr-only">{`${spoken} `}</span>}
        <span className="min-w-0">{label}</span>
      </span>
    );
  }
  return (
    <span
      className={`inline-flex items-center gap-2 text-sm font-medium text-gray-900 ${wrap ? 'min-w-0 max-w-full' : 'whitespace-nowrap'}`}
      data-testid={testId}
      data-tone={tone}
      data-state={code}
    >
      <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${TONE_DOT[tone]}`} aria-hidden="true" />
      {wrap ? <span className="min-w-0 [overflow-wrap:anywhere]">{label}</span> : label}
    </span>
  );
}
