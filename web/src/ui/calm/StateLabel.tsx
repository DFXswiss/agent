// A state in words (ADR-796): the word the calling screen read from its own catalog, with the status ring of the DFX
// Work design in front of it (`ring.tsx`: the ring of its tone, or the kind the caller names where five tones are too
// few – a session, an operation, a check, a job). The block never shows the code of a state; a caller may pass it for
// tests and guards, where it becomes `data-state` only, and further `data-*` attributes of its own (`data`).
//
// The lozenge of work management (ADR-906 section 10; `ui/work/Lozenge.tsx`, WM-06) is this block with `fill`: the
// word on a surface in the colour of a status category, without the ring, in the theme's tokens of that category.
import { type RingKind, RingMark, TONE_RING } from './ring';
import type { Tone } from './tone';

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
  /** The ring when the tone's does not say enough (absent: the ring of the tone). */
  readonly ring?: RingKind;
  /** The code of the state: never shown, `data-state` of the badge. */
  readonly code?: string;
  readonly testId?: string;
  /** Further `data-*` attributes of the caller (its own tests and guards). */
  readonly data?: Readonly<Record<`data-${string}`, string>>;
  /** `status` for a state a screen reader announces when it changes (a warning with its reasons). */
  readonly role?: 'status';
  /** A label that may be wider than its place (a sentence, a state in a narrow row): it wraps within its line instead,
   *  so it never makes a phone's page scroll sideways (06-web.md section 12.3c, C12). */
  readonly wrap?: boolean;
  /** A lozenge: the word on the surface of this category instead of the ring (module comment). */
  readonly fill?: Fill;
  /** Words read before the label by a screen reader only (a lozenge: "Status:"), where the place does not say it. */
  readonly spoken?: string;
}

export function StateLabel(props: StateLabelProps) {
  const { label, tone = 'neutral', code, testId = 'calm.state', fill, spoken, data, wrap = false } = props;
  if (fill !== undefined) {
    return (
      <span
        className={`inline-flex max-w-full items-center rounded px-2 text-xs font-semibold uppercase leading-5 tracking-wide [overflow-wrap:anywhere] ${FILL[fill]}`}
        data-testid={testId}
        data-fill={fill}
        data-state={code}
        {...data}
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
      role={props.role}
      {...data}
    >
      <RingMark kind={props.ring ?? TONE_RING[tone]} />
      {wrap ? <span className="min-w-0 [overflow-wrap:anywhere]">{label}</span> : label}
    </span>
  );
}
