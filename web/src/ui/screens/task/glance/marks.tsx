// The marks of the task at a glance: a state is told by an icon and a word, never by its colour alone (06-web.md
// section 12.3). The icons are drawn in `currentColor` (no colour of their own) and are hidden from assistive
// technology, which reads the word. The tones are the calm tones of `ui/calm/tone.ts`; their surfaces are theme
// tokens (`web/theme/tokens.ts`), so a pill reads in the light and in the dark theme.
import type { ReactNode } from 'react';
import type { Tone } from '../../../calm/tone';

export type IconName =
  | 'check'
  | 'cross'
  | 'clock'
  | 'pause'
  | 'run'
  | 'question'
  | 'minus'
  | 'alert'
  | 'merge'
  | 'pull'
  | 'draft'
  | 'closed'
  | 'undo'
  | 'external';

const PATHS: Readonly<Record<IconName, ReactNode>> = {
  check: <path d="M4 10.5l4 4 8-9" />,
  cross: <path d="M5 5l10 10M15 5L5 15" />,
  clock: (
    <>
      <circle cx="10" cy="10" r="7" />
      <path d="M10 6v4l3 2" />
    </>
  ),
  pause: <path d="M7.5 5v10M12.5 5v10" />,
  run: <path d="M7 5l8 5-8 5z" />,
  question: (
    <>
      <path d="M7.5 7.5a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .8-1 1.5v.7" />
      <path d="M10 14.8v.2" />
    </>
  ),
  minus: <path d="M5 10h10" />,
  alert: (
    <>
      <path d="M10 3l8 14H2z" />
      <path d="M10 8v4M10 14.5v.2" />
    </>
  ),
  merge: (
    <>
      <circle cx="6" cy="4.5" r="1.8" />
      <circle cx="6" cy="15.5" r="1.8" />
      <circle cx="14.5" cy="10" r="1.8" />
      <path d="M6 6.3v7.4M6 6.3c0 3 3.5 3.7 6.7 3.7" />
    </>
  ),
  pull: (
    <>
      <circle cx="6" cy="4.5" r="1.8" />
      <circle cx="6" cy="15.5" r="1.8" />
      <circle cx="14" cy="15.5" r="1.8" />
      <path d="M6 6.3v7.4M14 13.7V8a2.5 2.5 0 0 0-2.5-2.5H9M10.5 4l-1.5 1.5L10.5 7" />
    </>
  ),
  draft: (
    <>
      <circle cx="6" cy="4.5" r="1.8" />
      <circle cx="6" cy="15.5" r="1.8" />
      <path d="M6 6.3v7.4M14 6v1M14 10v1M14 14v1" />
    </>
  ),
  closed: (
    <>
      <circle cx="6" cy="4.5" r="1.8" />
      <circle cx="6" cy="15.5" r="1.8" />
      <path d="M6 6.3v7.4M12 4l4 4M16 4l-4 4" />
    </>
  ),
  undo: <path d="M7 5L3.5 8.5 7 12M4 8.5h7.5a4 4 0 0 1 0 8H9" />,
  external: <path d="M11 4h5v5M16 4l-7 7M14 12v4H4V6h4" />,
};

export function Icon({ name, className = 'h-4 w-4' }: { readonly name: IconName; readonly className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      className={`shrink-0 ${className}`}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      data-icon={name}
    >
      {PATHS[name]}
    </svg>
  );
}

/** The surface, text and line of a pill in each tone (theme tokens: the same step reads in both themes). */
export const PILL: Readonly<Record<Tone, string>> = {
  neutral: 'border-gray-200 bg-gray-100 text-gray-700',
  good: 'border-green-200 bg-green-50 text-green-800',
  warn: 'border-amber-300 bg-amber-50 text-amber-800',
  bad: 'border-red-200 bg-red-50 text-red-800',
  busy: 'border-blue-200 bg-blue-50 text-blue-800',
};

/** A state as an icon and a word on the surface of its tone. */
export function Pill({
  tone,
  icon,
  children,
  testId,
  code,
  large = false,
}: {
  readonly tone: Tone;
  readonly icon: IconName;
  readonly children: ReactNode;
  readonly testId: string;
  /** The code of the state: never shown, `data-state` of the pill. */
  readonly code?: string;
  readonly large?: boolean;
}) {
  return (
    <span
      className={`inline-flex max-w-full items-center gap-1.5 rounded-full border font-medium ${PILL[tone]} ${
        large ? 'px-3 py-1 text-base' : 'px-2.5 py-0.5 text-sm'
      }`}
      data-testid={testId}
      data-tone={tone}
      data-state={code}
    >
      <Icon name={icon} className={large ? 'h-5 w-5' : 'h-4 w-4'} />
      <span className="min-w-0 break-words">{children}</span>
    </span>
  );
}
