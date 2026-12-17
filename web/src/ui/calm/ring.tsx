// The status ring of the DFX Work design (06-web.md section 12.3a, "Status"): the 16 px mark in front of a state's word
// in `StateLabel`, in place of a dot. Seven kinds: idle (dashed), waiting (half arc and a centre), working (a quarter
// arc), passed (a thin ring with a check), done (a disc with a check), failed (a disc with a cross), cancelled (a ring
// with a stroke). A tone of calm pages has its ring (`TONE_RING`); a caller with more than the five tones names the kind.
// The ring's track, the disc of "done" and its check are tokens of the theme (`theme/tokens.ts`); the status colours are
// the same in both themes, written into the SVG like the status marks of the task list.
import type { ReactNode } from 'react';
import type { Tone } from './tone';

/** The kinds of ring. */
export type RingKind = 'idle' | 'wait' | 'work' | 'ok' | 'done' | 'bad' | 'cancel';

/** The ring of each tone of calm pages. */
export const TONE_RING: Readonly<Record<Tone, RingKind>> = {
  neutral: 'idle',
  good: 'ok',
  warn: 'wait',
  bad: 'bad',
  busy: 'work',
};

/** The circumference of the ring (radius 6). */
const RC = 2 * Math.PI * 6;
const BLUE = '#1e6ef7';
const WAIT = '#eab308';
const IDLE = '#8d98aa';
const OK = '#16a34a';
const BAD = '#dc2626';

function Svg({ kind, children }: { readonly kind: RingKind; readonly children: ReactNode }) {
  return (
    <svg className="h-4 w-4 shrink-0" viewBox="0 0 16 16" aria-hidden="true" focusable="false" data-ring={kind}>
      {children}
    </svg>
  );
}

/** The drawn ring of a kind (decorative: the word beside it names the state). */
export function RingMark({ kind }: { readonly kind: RingKind }) {
  switch (kind) {
    case 'done':
      return (
        <Svg kind={kind}>
          <circle cx="8" cy="8" r="7" className="fill-theme-mark-closed" />
          <path
            d="M5 8.2l2 2 4-4.2"
            fill="none"
            className="stroke-theme-mark-closed-check"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </Svg>
      );
    case 'bad':
      return (
        <Svg kind={kind}>
          <circle cx="8" cy="8" r="7" fill={BAD} />
          <path d="M5.5 5.5l5 5M10.5 5.5l-5 5" fill="none" stroke="white" strokeWidth="1.8" strokeLinecap="round" />
        </Svg>
      );
    case 'ok':
      return (
        <Svg kind={kind}>
          <circle cx="8" cy="8" r="6" fill="none" stroke={OK} strokeWidth="1.5" />
          <path
            d="M5.6 8.1l1.7 1.7 3.1-3.3"
            fill="none"
            stroke={OK}
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </Svg>
      );
    case 'cancel':
      return (
        <Svg kind={kind}>
          <circle cx="8" cy="8" r="6" fill="none" stroke={IDLE} strokeWidth="2" />
          <path d="M4 12L12 4" stroke={IDLE} strokeWidth="2" strokeLinecap="round" />
        </Svg>
      );
    case 'idle':
      return (
        <Svg kind={kind}>
          <circle cx="8" cy="8" r="6" fill="none" stroke={IDLE} strokeWidth="2" strokeDasharray="2.4 2.3" />
        </Svg>
      );
    default: {
      const waiting = kind === 'wait';
      return (
        <Svg kind={kind}>
          <circle cx="8" cy="8" r="6" fill="none" className="stroke-gray-200" strokeWidth="2" />
          <circle
            cx="8"
            cy="8"
            r="6"
            fill="none"
            stroke={waiting ? WAIT : BLUE}
            strokeWidth="2"
            strokeLinecap="round"
            strokeDasharray={`${((waiting ? 0.5 : 0.25) * RC).toFixed(2)} ${RC.toFixed(2)}`}
            transform="rotate(-90 8 8)"
          />
          {waiting && <circle cx="8" cy="8" r="2.5" fill={WAIT} />}
        </Svg>
      );
    }
  }
}
