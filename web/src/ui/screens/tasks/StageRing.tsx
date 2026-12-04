// Status ring and activity phrase of a task on the overview. The ring is the template's final arc (no spin and no dash
// animation): waiting is a half arc with a dot, working a quarter arc, no agent a dashed circle, closed a check.
// The phrase is a short local wording of the last activity against `now`, never a millisecond clock time.
import type { AgentState } from '../../../core/attention/agent-state';
import { parseTime } from '../../../core/encoding/time';
import { formatEventTime, localTimeZone, type I18n, type Locale } from '../../../core/i18n';
import { useI18n } from '../../i18n';
import type { BoardStage } from './board';

const RC = 2 * Math.PI * 6;
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

const ARC: Readonly<Record<'waiting' | 'working', { readonly color: string; readonly fraction: number }>> = {
  waiting: { color: 'var(--warn)', fraction: 0.5 },
  working: { color: 'var(--blue-500)', fraction: 0.25 },
};

const formats = new Map<string, Intl.DateTimeFormat>();

function cachedFormat(key: string, create: () => Intl.DateTimeFormat): Intl.DateTimeFormat {
  const existing = formats.get(key);
  if (existing !== undefined) return existing;
  const created = create();
  formats.set(key, created);
  return created;
}

function clockText(epochMs: number, locale: Locale, timeZone: string): string {
  return cachedFormat(
    `clock ${locale} ${timeZone}`,
    () =>
      new Intl.DateTimeFormat(locale, {
        timeZone,
        hourCycle: 'h23',
        hour: '2-digit',
        minute: '2-digit',
      }),
  ).format(epochMs);
}

function dateText(epochMs: number, locale: Locale, timeZone: string): string {
  return cachedFormat(
    `date ${locale} ${timeZone}`,
    () => new Intl.DateTimeFormat(locale, { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }),
  ).format(epochMs);
}

/** `YYYY-MM-DD` in `timeZone`. Parts are zero-padded so they match `previousDay`'s ISO date. */
function calendarDay(epochMs: number, timeZone: string): string {
  const parts = cachedFormat(
    `day ${timeZone}`,
    () =>
      new Intl.DateTimeFormat('en-US', {
        timeZone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
      }),
  ).formatToParts(epochMs);
  let year = '';
  let month = '';
  let day = '';
  for (const part of parts) {
    if (part.type === 'year') year = part.value;
    if (part.type === 'month') month = part.value;
    if (part.type === 'day') day = part.value;
  }
  return `${year}-${month}-${day}`;
}

/** The calendar day before `day` (`YYYY-MM-DD`), including a month or year boundary. */
function previousDay(day: string): string {
  const [year, month, date] = day.split('-').map(Number) as [number, number, number];
  return new Date(Date.UTC(year, month - 1, date - 1)).toISOString().slice(0, 10);
}

function dayRelation(atMs: number, now: number, timeZone: string): 'today' | 'yesterday' | 'older' {
  const today = calendarDay(now, timeZone);
  const event = calendarDay(atMs, timeZone);
  if (event === today) return 'today';
  if (event === previousDay(today)) return 'yesterday';
  return 'older';
}

function durationText(elapsedMs: number, t: I18n['t']): string {
  if (elapsedMs < MINUTE) return t('tasks.activity.duration.seconds');
  if (elapsedMs < HOUR) return t('tasks.activity.duration.minutes', { n: Math.floor(elapsedMs / MINUTE) });
  if (elapsedMs < DAY) return t('tasks.activity.duration.hours', { n: Math.floor(elapsedMs / HOUR) });
  return t('tasks.activity.duration.days', { n: Math.floor(elapsedMs / DAY) });
}

function dash(fraction: number): string {
  return `${(fraction * RC).toFixed(2)} ${RC.toFixed(2)}`;
}

function RingMark({ stage }: { readonly stage: BoardStage }) {
  if (stage === 'closed') {
    return (
      <>
        <circle cx="8" cy="8" r="7" fill="var(--navy-800)" />
        <path
          d="M5 8.2l2 2 4-4.2"
          fill="none"
          stroke="#fff"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      </>
    );
  }
  if (stage === 'no-agent') {
    return (
      <circle cx="8" cy="8" r="6" fill="none" stroke="var(--neutral-500)" strokeWidth="2" strokeDasharray="2.4 2.3" />
    );
  }
  const arc = ARC[stage];
  return (
    <>
      <circle className="dw-ring-track" cx="8" cy="8" r="6" />
      <circle className="dw-ring-arc" cx="8" cy="8" r="6" stroke={arc.color} strokeDasharray={dash(arc.fraction)} />
      {stage === 'waiting' ? <circle cx="8" cy="8" r="2.5" fill={arc.color} /> : null}
    </>
  );
}

/** Ring plus the stage word. `testId` stays the id the status had in that place. */
export function StageRing({
  stage,
  testId,
  state,
  agent,
}: {
  readonly stage: BoardStage;
  readonly testId: string;
  readonly state?: string;
  readonly agent?: AgentState;
}) {
  const { t } = useI18n();
  const word = t(`tasks.board.stage.${stage}`);
  return (
    <span
      className="dw-ring"
      role="img"
      aria-label={word}
      data-testid={testId}
      data-stage={stage}
      data-state={state}
      data-agent={agent}
    >
      <svg viewBox="0 0 16 16" aria-hidden="true">
        <RingMark stage={stage} />
      </svg>
      <span className="dw-ring-label">{word}</span>
    </span>
  );
}

/** Short activity phrase for one board stage. `at` is a header time; `now` is epoch milliseconds. */
export function activityPhrase(stage: BoardStage, at: string, now: number, t: I18n['t'], locale: Locale): string {
  const atMs = parseTime(at);
  if (stage === 'waiting' || stage === 'working') {
    const duration = durationText(now - atMs, t);
    return t(stage === 'waiting' ? 'tasks.activity.waiting' : 'tasks.activity.working', { duration });
  }
  const zone = localTimeZone();
  const when = dayRelation(atMs, now, zone);
  if (stage === 'closed') {
    return when === 'today'
      ? t('tasks.activity.closed.today', { time: clockText(atMs, locale, zone) })
      : t('tasks.activity.closed.older', { date: dateText(atMs, locale, zone) });
  }
  if (when === 'today') return t('tasks.activity.no-agent.today', { time: clockText(atMs, locale, zone) });
  if (when === 'yesterday') return t('tasks.activity.no-agent.yesterday', { time: clockText(atMs, locale, zone) });
  return t('tasks.activity.no-agent.older', {
    date: dateText(atMs, locale, zone),
    time: clockText(atMs, locale, zone),
  });
}

/** The phrase, with the full event time (milliseconds included) only as the tooltip. */
export function OverviewActivity({
  stage,
  at,
  now,
  testId,
}: {
  readonly stage: BoardStage;
  readonly at: string;
  readonly now: number;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const title = formatEventTime(parseTime(at), { locale, timeZone: localTimeZone(), now });
  return (
    <span className="dw-activity" data-testid={testId}>
      <time dateTime={at} title={title}>
        {activityPhrase(stage, at, now, t, locale)}
      </time>
    </span>
  );
}
