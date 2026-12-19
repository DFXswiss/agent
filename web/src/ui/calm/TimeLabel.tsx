// A time on a calm page (ADR-796, 06-web.md section 12.4): never milliseconds.
// - `relative` (lists): "5 min. ago", "yesterday", by locale. The label is a button (keyboard and touch, a full touch
//   target) that shows the exact local date and time beside it – not a tooltip that only a mouse reaches.
// - `until` (a reset): "in 2 hr 14 min", "now" once the time is reached; the exact time on demand the same way.
// - `log`: absolute `HH:MM:SS`, the date in front when it is not today.
// - `exact`: the local date and time to the minute.
// `plain` leaves the button away for a place that is a control itself (a row that is one link).
// Every variant has the design's look of a time (the prototype's `PROTO.time`: monospace, 12 px, the tertiary text
// colour) and the exact local date and time as its tooltip for a mouse; the button keeps it reachable by keyboard and
// touch (06-web.md section 12.3c C7).
// The clock is the caller's `now` (a list passes one clock to all its rows); without it the label reads the browser
// time twice a minute.
import '../../core/i18n/lazy/calm';
import { useId, useState } from 'react';
import { exactTime, logTime, relativeTime, untilLabel } from '../../core/calm/time';
import { formatTime } from '../../core/encoding/time';
import { localTimeZone } from '../../core/i18n';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';

/** The look of a time in the design (`PROTO.time`): monospace, 12 px, the tertiary text colour. */
export const TIME = 'whitespace-nowrap font-mono text-xs tabular-nums text-gray-500';

/** How often a label without the caller's clock reads the time. */
export const CLOCK_MS = 30_000;

export type TimeVariant = 'relative' | 'until' | 'log' | 'exact';

export interface TimeLabelProps {
  /** The time in Unix milliseconds. */
  readonly at: number;
  readonly variant?: TimeVariant;
  /** The clock in Unix milliseconds (default: the browser time, read every 30 s). */
  readonly now?: number;
  /** The zone of the shown times (default: the user's). */
  readonly timeZone?: string;
  /** No button for the exact time (the label stands inside another control). */
  readonly plain?: boolean;
  /** The test id of the block; the button is `<testId>.toggle`, the exact time `<testId>.exact`. */
  readonly testId?: string;
}

export function TimeLabel({
  at,
  variant = 'relative',
  now,
  timeZone = localTimeZone(),
  plain = false,
  testId = 'calm.time',
}: TimeLabelProps) {
  const { t, locale } = useI18n();
  const clock = useNow(now === undefined, CLOCK_MS);
  const [open, setOpen] = useState(false);
  const exactId = useId();
  const options = { locale, timeZone, now: now ?? clock };
  const iso = formatTime(at);
  const text =
    variant === 'log'
      ? logTime(at, options)
      : variant === 'exact'
        ? exactTime(at, options)
        : variant === 'relative'
          ? relativeTime(at, options)
          : untilLabel(at, options, t);
  if (plain || variant === 'log' || variant === 'exact') {
    return (
      <time dateTime={iso} className={TIME} title={exactTime(at, options)} data-testid={testId} data-variant={variant}>
        {text}
      </time>
    );
  }
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-2" data-testid={testId} data-variant={variant}>
      <button
        type="button"
        // a full touch target around a text of the size of its line (the negative margin keeps the line's height)
        className={`-my-3 inline-flex min-h-11 min-w-11 items-center rounded text-left decoration-gray-400 decoration-dotted underline-offset-4 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ${TIME}`}
        title={exactTime(at, options)}
        aria-label={t('calm.time.exact', { time: text })}
        aria-expanded={open}
        aria-controls={exactId}
        onClick={() => setOpen(!open)}
        data-testid={`${testId}.toggle`}
      >
        <time dateTime={iso}>{text}</time>
      </button>
      <span
        id={exactId}
        hidden={!open}
        className="whitespace-nowrap tabular-nums text-gray-600"
        data-testid={`${testId}.exact`}
      >
        {open && exactTime(at, options)}
      </span>
    </span>
  );
}
