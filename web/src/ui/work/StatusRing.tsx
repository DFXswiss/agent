// Status in the DFX Work design (06-web.md section 12.3a, "Status"): a 16 px ring and one word. No chip, no coloured
// frame, no dot.
//
// - A **task** has five states, in this order: Waiting for merge, Waiting, Running, No agent, Finished. The state is read
//   from what the hub names on the task's attention record (`situation` and `overview`,
//   contracts/changes/HOME-COUNTS.md); the client derives nothing: the merge situation is "Waiting for merge", the
//   overview `waiting` is "Waiting", `working` is "Running", the other open tasks are "No agent", and a closed task
//   (no situation) is "Finished".
// - Every other status word (a session, an operation, a device) keeps its own word and takes the ring of its kind
//   (`RingMark`): idle (dashed), waiting (half arc and a centre), working (a quarter arc), passed (a thin ring with a
//   check), done (a disc with a check), failed (a disc with a cross), cancelled (a ring with a stroke).
//
// The ring's track, the disc of a finished task and its check are tokens of the theme (`theme/tokens.ts`); the status
// colours are the same in both themes.
import type { ReactNode } from 'react';
import type { AttentionRow } from '../../core/store/slices/attention';
import { useI18n } from '../i18n';

/** The five states of a task, in their order (the sort order of a status column). */
export const TASK_STATUSES = ['merge', 'waiting', 'working', 'no_agent', 'done'] as const;
export type TaskStatus = (typeof TASK_STATUSES)[number];

/** The state of a task from its attention record, null while the record is not loaded. */
export function taskStatus(attention: Pick<AttentionRow, 'situation' | 'overview'> | undefined): TaskStatus | null {
  if (attention === undefined) return null;
  if (attention.situation === null) return 'done';
  if (attention.situation === 'merge') return 'merge';
  if (attention.overview === 'waiting') return 'waiting';
  if (attention.overview === 'working') return 'working';
  return 'no_agent';
}

/** The kinds of ring. */
export type RingKind = 'idle' | 'wait' | 'work' | 'ok' | 'done' | 'bad' | 'cancel';

/** The circumference of the ring (radius 6). */
const RC = 2 * Math.PI * 6;
const RING = 'h-4 w-4 shrink-0';
const BLUE = '#1e6ef7';
const WAIT = '#eab308';
const IDLE = '#8d98aa';
const OK = '#16a34a';
const BAD = '#dc2626';

function Svg({ kind, children }: { readonly kind: string; readonly children: ReactNode }) {
  return (
    <svg className={RING} viewBox="0 0 16 16" aria-hidden="true" focusable="false" data-ring={kind}>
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
      const share = waiting ? 0.5 : 0.25;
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
            strokeDasharray={`${(share * RC).toFixed(2)} ${RC.toFixed(2)}`}
            transform="rotate(-90 8 8)"
          />
          {waiting && <circle cx="8" cy="8" r="2.5" fill={WAIT} />}
        </Svg>
      );
    }
  }
}

const TASK_RING: Readonly<Record<Exclude<TaskStatus, 'merge'>, RingKind>> = {
  waiting: 'wait',
  working: 'work',
  no_agent: 'idle',
  done: 'done',
};

/** The drawn ring of a task's state; "Waiting for merge" has the merge mark in the ring. */
export function RingIcon({ status }: { readonly status: TaskStatus }) {
  if (status !== 'merge') return <RingMark kind={TASK_RING[status]} />;
  return (
    <Svg kind={status}>
      <circle cx="8" cy="8" r="6.5" fill="none" stroke={BLUE} strokeWidth="1.5" />
      <circle cx="6" cy="5.3" r="1.1" fill={BLUE} />
      <circle cx="6" cy="10.7" r="1.1" fill={BLUE} />
      <circle cx="10.4" cy="8" r="1.1" fill={BLUE} />
      <path
        d="M6 6.4v3.2M6.2 6.3c.4 1.3 1.6 1.7 3.1 1.7"
        fill="none"
        stroke={BLUE}
        strokeWidth="1.1"
        strokeLinecap="round"
      />
    </Svg>
  );
}

/** The ring and the word of a task's state; "Loading…" without a ring while the record is not loaded. */
export function StatusRing({
  attention,
  testId,
}: {
  readonly attention: Pick<AttentionRow, 'situation' | 'overview'> | undefined;
  readonly testId?: string;
}) {
  const { t } = useI18n();
  const status = taskStatus(attention);
  return (
    <span
      className="inline-flex items-center gap-2 whitespace-nowrap text-sm font-medium text-gray-900"
      data-testid={testId}
      data-status={status ?? ''}
    >
      {status !== null && <RingIcon status={status} />}
      {status === null ? t('attention.loading') : t(`attention.ring.${status}`)}
    </span>
  );
}

/** A status word with the ring of its kind (a session's, an operation's state). */
export function WordRing({
  kind,
  children,
  testId,
  data,
}: {
  readonly kind: RingKind;
  readonly children: ReactNode;
  readonly testId?: string;
  readonly data?: Readonly<Record<`data-${string}`, string>>;
}) {
  return (
    <span
      className="inline-flex items-center gap-2 whitespace-nowrap text-sm font-medium text-gray-900"
      data-testid={testId}
      {...data}
    >
      <RingMark kind={kind} />
      {children}
    </span>
  );
}
