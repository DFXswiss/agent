// Situation/stage ring and activity phrase of the task overview: final template marks and phrases without milliseconds.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AGENT_STATES, type AgentState } from '../../src/core/attention/agent-state';
import { parseTime } from '../../src/core/encoding/time';
import { createI18n, formatEventTime, localTimeZone, type Locale } from '../../src/core/i18n';
import type { I18n } from '../../src/core/i18n';
import { readSource } from '../helpers';
import { I18nProvider } from '../../src/ui/i18n';
import { stageOf, type BoardStage } from '../../src/ui/screens/tasks/board';
import { activityPhrase, OverviewActivity, StageRing } from '../../src/ui/screens/tasks/StageRing';

const STAGES = ['waiting', 'working', 'no-agent', 'closed'] as const satisfies readonly BoardStage[];

const WORDS: Record<Locale, Record<BoardStage, string>> = {
  de: { waiting: 'Braucht eine Entscheidung', working: 'Läuft', 'no-agent': 'Kein Agent', closed: 'Geschlossen' },
  en: { waiting: 'Needs a decision', working: 'Running', 'no-agent': 'No agent', closed: 'Closed' },
};

const AGENT_FOR: Record<BoardStage, AgentState> = {
  waiting: 'question',
  working: 'starting',
  'no-agent': 'none',
  closed: 'closed',
};

const STAGE_OF: Record<AgentState, BoardStage> = {
  question: 'waiting',
  merge: 'waiting',
  assigned: 'waiting',
  working: 'working',
  starting: 'working',
  failed: 'no-agent',
  paused: 'no-agent',
  result: 'no-agent',
  none: 'no-agent',
  closed: 'closed',
};

const RC = 2 * Math.PI * 6;
const arcDash = (fraction: number) => `${(fraction * RC).toFixed(2)} ${RC.toFixed(2)}`;
const iso = (ms: number): string => new Date(ms).toISOString();

function show(locale: Locale, node: React.ReactNode): void {
  render(<I18nProvider value={createI18n(locale)}>{node}</I18nProvider>);
}

/** Wall-clock `year-month-day hour:minute` in `zone`, as epoch milliseconds. */
function localInstant(zone: string, year: number, month: number, day: number, hour: number, minute: number): number {
  let ms = Date.UTC(year, month - 1, day, hour, minute, 0, 0);
  const format = new Intl.DateTimeFormat('en-US', {
    timeZone: zone,
    hourCycle: 'h23',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
  for (let step = 0; step < 4; step += 1) {
    const parts = format.formatToParts(ms);
    const read = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find((part) => part.type === type)!.value);
    const shown = Date.UTC(read('year'), read('month') - 1, read('day'), read('hour'), read('minute'), read('second'));
    const wanted = Date.UTC(year, month - 1, day, hour, minute, 0);
    if (shown === wanted) return ms;
    ms += wanted - shown;
  }
  throw new Error(`no instant for ${year}-${month}-${day} ${hour}:${minute} in ${zone}`);
}

function clock(ms: number, locale: Locale, zone: string): string {
  return new Intl.DateTimeFormat(locale, {
    timeZone: zone,
    hourCycle: 'h23',
    hour: '2-digit',
    minute: '2-digit',
  }).format(ms);
}

function date(ms: number, locale: Locale, zone: string): string {
  return new Intl.DateTimeFormat(locale, {
    timeZone: zone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(ms);
}

function expectMark(stage: BoardStage, svg: Element): void {
  expect(svg).toHaveAttribute('viewBox', '0 0 16 16');
  expect(svg).toHaveAttribute('aria-hidden', 'true');
  expect(svg.querySelector('.spin, .dash-spin')).toBeNull();
  if (stage === 'closed') {
    expect(svg.querySelectorAll('circle')).toHaveLength(1);
    const circle = svg.querySelector('circle');
    expect(circle).toHaveAttribute('r', '7');
    expect(circle).toHaveAttribute('fill', 'var(--navy-800)');
    const path = svg.querySelector('path');
    expect(path).toHaveAttribute('d', 'M5 8.2l2 2 4-4.2');
    expect(path).toHaveAttribute('fill', 'none');
    expect(path).toHaveAttribute('stroke', '#fff');
    expect(path).toHaveAttribute('stroke-width', '1.8');
    expect(path).toHaveAttribute('stroke-linecap', 'round');
    expect(path).toHaveAttribute('stroke-linejoin', 'round');
    return;
  }
  if (stage === 'no-agent') {
    const circle = svg.querySelector('circle');
    expect(svg.querySelectorAll('circle')).toHaveLength(1);
    expect(circle).toHaveAttribute('r', '6');
    expect(circle).toHaveAttribute('fill', 'none');
    expect(circle).toHaveAttribute('stroke', 'var(--neutral-500)');
    expect(circle).toHaveAttribute('stroke-width', '2');
    expect(circle).toHaveAttribute('stroke-dasharray', '2.4 2.3');
    expect(svg.querySelector('.dw-ring-track')).toBeNull();
    return;
  }
  const waiting = stage === 'waiting';
  expect(svg.querySelector('.dw-ring-track')).toHaveAttribute('r', '6');
  const arc = svg.querySelector('.dw-ring-arc');
  expect(arc).toHaveAttribute('r', '6');
  expect(arc).toHaveAttribute('stroke', waiting ? 'var(--warn)' : 'var(--blue-500)');
  expect(arc).toHaveAttribute('stroke-dasharray', arcDash(waiting ? 0.5 : 0.25));
  const dot = svg.querySelector('circle:not(.dw-ring-track):not(.dw-ring-arc)');
  if (waiting) {
    expect(dot).toHaveAttribute('r', '2.5');
    expect(dot).toHaveAttribute('fill', 'var(--warn)');
  } else {
    expect(dot).toBeNull();
  }
}

describe('stageOf', () => {
  it('maps every fine agent state onto the four board stages', () => {
    expect(AGENT_STATES).toHaveLength(Object.keys(STAGE_OF).length);
    for (const state of AGENT_STATES) expect(stageOf(state)).toBe(STAGE_OF[state]);
  });
});

describe('StageRing', () => {
  it('draws the final ring and the stage word', () => {
    for (const locale of ['de', 'en'] as const) {
      for (const stage of STAGES) {
        const { unmount } = render(
          <I18nProvider value={createI18n(locale)}>
            <StageRing stage={stage} testId="tasks.row.state" state="working" agent={AGENT_FOR[stage]} />
          </I18nProvider>,
        );
        const ring = screen.getByTestId('tasks.row.state');
        expect(ring).toHaveClass('dw-ring');
        expect(ring).toHaveAttribute('role', 'img');
        expect(ring).toHaveAttribute('aria-label', WORDS[locale][stage]);
        expect(ring).toHaveAttribute('data-stage', stage);
        expect(ring).toHaveAttribute('data-state', 'working');
        expect(ring).toHaveAttribute('data-agent', AGENT_FOR[stage]);
        expect(ring.querySelector('.dw-ring-label')).toHaveTextContent(WORDS[locale][stage]);
        expectMark(stage, ring.querySelector('svg')!);
        unmount();
      }
    }
    show('en', <StageRing stage="working" testId="tasks.preview.state" />);
    const preview = screen.getByTestId('tasks.preview.state');
    expect(preview).not.toHaveAttribute('data-state');
    expect(preview).not.toHaveAttribute('data-agent');
    expect(preview).toHaveAttribute('data-stage', 'working');
    expect(preview).toHaveAttribute('aria-label', 'Running');
  });

  it('uses the established situation word and its failed or ready ring', () => {
    const failed = render(
      <I18nProvider value={createI18n('de')}>
        <StageRing stage="no-agent" situation="stuck" testId="failed" />
      </I18nProvider>,
    );
    const stuck = screen.getByTestId('failed');
    expect(stuck).toHaveAttribute('aria-label', 'Steckt fest');
    expect(stuck).toHaveAttribute('data-situation', 'stuck');
    expect(stuck).toHaveAttribute('data-ring', 'failed');
    expect(stuck.querySelector('circle')).toHaveAttribute('fill', 'var(--red-500)');
    expect(stuck.querySelector('path')).toHaveAttribute('d', 'M5.5 5.5l5 5M10.5 5.5l-5 5');
    failed.unmount();

    show('en', <StageRing stage="no-agent" situation="result" testId="ready" />);
    const ready = screen.getByTestId('ready');
    expect(ready).toHaveAttribute('aria-label', 'Result ready');
    expect(ready).toHaveAttribute('data-ring', 'ready');
    expect(ready.querySelector('circle')).toHaveAttribute('stroke', '#16a34a');
    expect(ready.querySelector('path')).toHaveAttribute('d', 'M5.6 8.1l1.7 1.7 3.1-3.3');
    expect(ready.querySelector('path')).toHaveAttribute('stroke', '#16a34a');
  });
});

describe('activityPhrase', () => {
  const durations: readonly { readonly elapsed: number; readonly de: string; readonly en: string }[] = [
    { elapsed: 0, de: 'wenigen Sek.', en: 'a few sec' },
    { elapsed: 59_999, de: 'wenigen Sek.', en: 'a few sec' },
    { elapsed: 60_000, de: '1 Min', en: '1 min' },
    { elapsed: 90_000, de: '1 Min', en: '1 min' },
    { elapsed: 6 * 60_000, de: '6 Min', en: '6 min' },
    { elapsed: 3_599_999, de: '59 Min', en: '59 min' },
    { elapsed: 3_600_000, de: '1 Std', en: '1 h' },
    { elapsed: 5_400_000, de: '1 Std', en: '1 h' },
    { elapsed: 4 * 3_600_000, de: '4 Std', en: '4 h' },
    { elapsed: 86_399_999, de: '23 Std', en: '23 h' },
    { elapsed: 86_400_000, de: '1 Tg', en: '1 d' },
    { elapsed: 2 * 86_400_000 + 12 * 3_600_000, de: '2 Tg', en: '2 d' },
  ];

  it('names a rounded duration without milliseconds or seconds', () => {
    const now = Date.parse('2026-06-15T15:00:56.474Z');
    for (const locale of ['de', 'en'] as const) {
      const i18n = createI18n(locale);
      for (const row of durations) {
        for (const stage of ['waiting', 'working'] as const) {
          const phrase = activityPhrase(stage, iso(now - row.elapsed), now, i18n.t, locale);
          const duration = locale === 'de' ? row.de : row.en;
          const expected =
            stage === 'waiting'
              ? locale === 'de'
                ? `Wartet seit ${duration}`
                : `Waiting for ${duration}`
              : locale === 'de'
                ? `Aktiv vor ${duration}`
                : `Active ${duration} ago`;
          expect(phrase).toBe(expected);
          expect(phrase).not.toContain('474');
          expect(phrase).not.toMatch(/\d{2}:\d{2}:\d{2}/);
          expect(phrase).not.toMatch(/\d{2}:\d{2}[.,]\d{3}/);
        }
      }
    }
  });

  it('names today, yesterday and an older day without milliseconds', () => {
    const zone = localTimeZone();
    const now = localInstant(zone, 2026, 3, 1, 12, 0);
    const today = localInstant(zone, 2026, 3, 1, 9, 18);
    const later = localInstant(zone, 2026, 3, 1, 23, 50);
    const yesterday = localInstant(zone, 2026, 2, 28, 16, 40);
    const yesterdayEarly = localInstant(zone, 2026, 2, 28, 0, 30);
    const beforeYesterday = localInstant(zone, 2026, 2, 27, 23, 10);
    const older = localInstant(zone, 2026, 1, 15, 8, 5);
    expect(clock(today, 'de', zone)).toBe('09:18');
    expect(clock(today, 'en', zone)).toBe('09:18');
    expect(clock(yesterday, 'en', zone)).toBe('16:40');
    expect(clock(older, 'de', zone)).toBe('08:05');
    expect(clock(later, 'de', zone)).toBe('23:50');
    expect(clock(yesterdayEarly, 'en', zone)).toBe('00:30');

    const phrase = (locale: Locale, stage: BoardStage, at: number, i18n: I18n) =>
      activityPhrase(stage, iso(at), now, i18n.t, locale);

    for (const locale of ['de', 'en'] as const) {
      const i18n = createI18n(locale);
      const de = locale === 'de';
      expect(phrase(locale, 'no-agent', today, i18n)).toBe(de ? 'Heute 09:18' : 'Today 09:18');
      expect(phrase(locale, 'no-agent', later, i18n)).toBe(de ? 'Heute 23:50' : 'Today 23:50');
      expect(phrase(locale, 'no-agent', yesterday, i18n)).toBe(de ? 'Gestern 16:40' : 'Yesterday 16:40');
      expect(phrase(locale, 'no-agent', yesterdayEarly, i18n)).toBe(de ? 'Gestern 00:30' : 'Yesterday 00:30');
      expect(phrase(locale, 'no-agent', beforeYesterday, i18n)).toBe(
        `${date(beforeYesterday, locale, zone)} ${clock(beforeYesterday, locale, zone)}`,
      );
      expect(phrase(locale, 'no-agent', older, i18n)).toBe(`${date(older, locale, zone)} 08:05`);
      expect(phrase(locale, 'closed', today, i18n)).toBe(de ? 'Fertig um 09:18' : 'Done at 09:18');
      expect(phrase(locale, 'closed', later, i18n)).toBe(de ? 'Fertig um 23:50' : 'Done at 23:50');
      expect(phrase(locale, 'closed', yesterday, i18n)).toBe(
        de ? `Fertig am ${date(yesterday, locale, zone)}` : `Done on ${date(yesterday, locale, zone)}`,
      );
      expect(phrase(locale, 'closed', older, i18n)).toBe(
        de ? `Fertig am ${date(older, locale, zone)}` : `Done on ${date(older, locale, zone)}`,
      );
      for (const text of [
        phrase(locale, 'no-agent', older, i18n),
        phrase(locale, 'closed', yesterday, i18n),
        phrase(locale, 'closed', today, i18n),
      ]) {
        expect(text).not.toMatch(/\d{2}:\d{2}:\d{2}/);
        expect(text).not.toMatch(/\d{2}:\d{2}[.,]\d{3}/);
      }
    }
  });
});

describe('OverviewActivity', () => {
  it('shows the phrase and keeps milliseconds only in the tooltip', () => {
    const now = Date.parse('2026-06-15T15:00:56.474Z');
    const at = now - 6 * 60_000;
    show('de', <OverviewActivity stage="waiting" at={iso(at)} now={now} testId="tasks.row.activity" />);
    const row = screen.getByTestId('tasks.row.activity');
    const time = row.querySelector('time');
    expect(row).toHaveClass('dw-activity');
    expect(time).toHaveAttribute('dateTime', iso(at));
    expect(time).toHaveTextContent('Wartet seit 6 Min');
    const title = time?.getAttribute('title');
    expect(title).toBe(formatEventTime(parseTime(iso(at)), { locale: 'de', timeZone: localTimeZone(), now }));
    expect(title).toMatch(/\d{2}:\d{2}[.,]\d{3}/);
    expect(title).not.toBe('Wartet seit 6 Min');

    const zone = localTimeZone();
    const laterNow = localInstant(zone, 2026, 3, 1, 12, 0);
    const older = localInstant(zone, 2026, 1, 15, 8, 5);
    const { unmount } = render(
      <I18nProvider value={createI18n('en')}>
        <OverviewActivity stage="no-agent" at={iso(older)} now={laterNow} testId="tasks.preview.activity" />
      </I18nProvider>,
    );
    unmount();
    show('en', <OverviewActivity stage="closed" at={iso(older)} now={laterNow} testId="tasks.preview.activity" />);
    const preview = screen.getByTestId('tasks.preview.activity');
    const previewTime = preview.querySelector('time');
    expect(previewTime).toHaveTextContent(`Done on ${date(older, 'en', zone)}`);
    expect(previewTime).toHaveAttribute(
      'title',
      formatEventTime(parseTime(iso(older)), { locale: 'en', timeZone: zone, now: laterNow }),
    );
    expect(previewTime?.textContent ?? '').not.toMatch(/\d{2}:\d{2}[.,]\d{3}/);
  });
});

describe('task overview stylesheet', () => {
  it('keeps the Start select chevron and inset on Tasks fields', () => {
    const css = readSource('src/index.css');
    expect(css).toContain('.dw-start select,\n  .dw-tasks select');
    expect(css).toContain("viewBox='0 0 24 24'");
    expect(css).toContain('background-position: right 20px center;');
    expect(css).toContain('background-size: 16px;');
    expect(css).toContain('padding-right: 48px !important;');
    expect(css).not.toContain('padding: 0 40px 0 16px;');
    expect(css).not.toContain('background-position: right 16px center;');
    expect(css).toContain('padding-right: 8px !important;');
    expect(css).toContain('.dw-ring-arc');
    expect(css).toContain('transform: rotate(-90deg);');
    expect(css).toContain('.dw-activity');
  });
});
