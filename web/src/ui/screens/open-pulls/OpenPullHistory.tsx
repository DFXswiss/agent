// The chart at the top of the Pull Requests page (ADR-1516 section 8): how many pull requests were open at each time -
// an absolute stock, never creations, merges or net changes - in exactly the repositories and pull requests the page's
// table counts, from the hub's own snapshots (`GET /v1/orgs/{org}/pulls/open-history`, `core/repos/openHistory.ts`).
//
// - Everyone, or with a chosen person (the responsible-person filter of the page, `filters.ts`: on the one page the
//   reader's own pull requests by default) the hub's figures of that person in the workgroup of the address (`wg`, else
//   the default one). The page attributes nothing itself: no GitHub author and no person of today.
// - The window is 24 hours, 7 or 30 days (`?history=`, default 30 days), with the monitoring's range switch.
// - The shared chart of the monitoring (`ui/charts/Chart`): a time axis, a localized tooltip of date and count, below
//   the wide breakpoint the drawing across the card with its value and time range (ADR-3670), the theme's colours in light and dark, and "Data table" as the accessible alternative. A
//   partial or missing slot is null: the line breaks there, never a zero and never a line across a gap.
// - Honest states: reading, a failed read with "Reload", no snapshot yet, one snapshot (its figure in a sentence, no
//   line), no complete slot in the window; beside the chart the freshness (the newest snapshot and since when the hub
//   takes them) and how many slots are gaps. A newest snapshot older than two slots is said. A history of one single
//   snapshot is a sentence; every other window with a complete slot is the chart, a count between gaps as a dot.
// - Where the points begin to count another number of repositories (`coverage` of the answer), the slot is marked
//   "{n} repositories from here" in the tooltip and the data table, and the newest such slot is named beside the chart:
//   a step of the line there comes from the repositories. Earlier points stay as the hub took them.
//
// The chart reads again when its window, person or org changes, on "Reload", every five minutes while the page is
// visible and when it becomes visible again (the shared `useFreshReload`); an answer of an older read is dropped.
import '../../../core/i18n/lazy/repos';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { logTime } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { Range } from '../../../core/monitoring/series';
import {
  completePoints,
  coverageChanges,
  DEFAULT_HISTORY_DAYS,
  HISTORY_DAYS,
  type HistoryDays,
  historyChartData,
  loadOpenHistory,
  type OpenHistory,
} from '../../../core/repos/openHistory';
import { sendErrorCode } from '../../../core/tasks/send';
import { Info } from '../../calm/Info';
import { ReadState } from '../../calm/ReadState';
import { useQueryParam } from '../../calm/useQuery';
import { Chart } from '../../charts/Chart';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useUnits } from '../monitoring/units';
import { namedPerson } from '../../../core/pulls/filters';
import { useAgeChoice, usePersonChoice, useWgChoice } from './filters';

/** The key of the window in the address. */
export const HISTORY_KEY = 'history';
/** The fallback read while the page is visible. */
export const HISTORY_FALLBACK_MS = 300_000;

/** The windows as the monitoring's range switch names them. */
const RANGE_OF: Readonly<Record<HistoryDays, string>> = { 1: '24h', 7: '7d', 30: '30d' };
const RANGES: readonly Range[] = HISTORY_DAYS.map((days) => ({ id: RANGE_OF[days] }));

function daysOf(id: string): HistoryDays {
  return HISTORY_DAYS.find((days) => RANGE_OF[days] === id) ?? DEFAULT_HISTORY_DAYS;
}

/** The person of the reads for a choice: an ID, or `mine` for the reader (the hub reads it as the caller, so the chart
 *  waits for nothing); null for everyone, also for any other value (the hub would refuse it). */
export const personOf = (choice: string): string | null => namedPerson(choice) || null;

/** A label of the value axis: whole pull requests only, so the axis names no fraction between two counts and no
 *  value below zero. */
export const wholeCounts =
  (format: (value: number) => string) =>
  (value: number): string =>
    Number.isInteger(value) && value >= 0 ? format(value) : '';

interface HistoryRead {
  readonly answer: OpenHistory | null;
  /** When the answer arrived (Unix milliseconds): the "now" of its freshness, null without an answer. */
  readonly readAt: number | null;
  readonly error: string | null;
  readonly reload: () => void;
}

/** The history of `org` for the window and the person (in the workgroup of the address), one read at a time; an older
 *  answer is dropped. */
export function useOpenHistory(
  org: string,
  days: HistoryDays,
  person: string | null,
  age: string | null = null,
): HistoryRead {
  const { app } = useAppEnv();
  const chosen = useWgChoice();
  const wg = person === null ? null : chosen;
  const key = `${org} ${days} ${person ?? ''} ${age ?? ''} ${wg ?? ''}`;
  const [state, setState] = useState<{
    readonly key: string;
    readonly answer: OpenHistory | null;
    readonly readAt: number | null;
    readonly error: string | null;
  } | null>(null);
  const seq = useRef(0);
  const alive = useRef(true);
  const read = useCallback(() => {
    seq.current += 1;
    const mine = seq.current;
    loadOpenHistory(app.tasks, org, days, person, age, wg).then(
      (answer) => {
        if (alive.current && seq.current === mine) setState({ key, answer, readAt: Date.now(), error: null });
      },
      (failure: unknown) => {
        if (alive.current && seq.current === mine)
          setState({ key, answer: null, readAt: null, error: sendErrorCode(failure) });
      },
    );
  }, [app, org, days, person, age, wg, key]);
  useEffect(() => {
    alive.current = true;
    read();
    return () => {
      alive.current = false;
    };
  }, [read]);
  useFreshReload(app.store, read, HISTORY_FALLBACK_MS, { focus: true });
  const current = state?.key === key ? state : null;
  return {
    answer: current?.answer ?? null,
    readAt: current?.readAt ?? null,
    error: current?.error ?? null,
    reload: read,
  };
}

/** The chart with its states (module comment). */
export function OpenPullHistory({ org }: { readonly org: string }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const [range, setRange] = useQueryParam(HISTORY_KEY);
  const days = daysOf(range);
  const person = personOf(usePersonChoice().choice);
  const { age } = useAgeChoice();
  const read = useOpenHistory(org, days, person, age);
  const answer = read.answer;
  const data = useMemo(() => (answer === null ? null : historyChartData(answer)), [answer]);
  const readAt = read.readAt ?? 0;
  const time = (at: number) => logTime(at, { locale, timeZone: localTimeZone(), now: readAt });
  const count = (value: number) => formatNumber(value, locale);
  const title = t(person === null ? 'repos.open.history.title' : 'repos.open.history.title.person');
  // with an age, the slots from before the hub counted per age are a gap of their own, said once with since when the
  // figures exist (ADR-1516 section 11): never a zero, never an estimate
  const absent = answer === null ? 0 : answer.points.filter((item) => item.state === 'absent').length;
  const complete = answer === null ? [] : completePoints(answer);
  const gaps = answer === null ? 0 : answer.points.length - complete.length;
  // where the points begin to count another number of repositories: the slot says so in the tooltip and the data table,
  // the newest one also stands beside the chart
  const changes = answer === null ? [] : coverageChanges(answer);
  const newest = changes.at(-1);
  const mark = (at: number) => {
    const found = changes.find((item) => item.at === at);
    return found === undefined ? '' : ` · ${t('repos.open.history.coverage', { count: count(found.repos) })}`;
  };
  const stale = answer?.latestAt != null && readAt - answer.latestAt > 2 * answer.slotSeconds * 1000;
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      data-testid="open-pulls.history"
      data-days={days}
      data-person={person ?? ''}
      data-age={age ?? ''}
    >
      {/* the range and, behind the (i), what the chart counts (calm page: the explanation on request, C6) */}
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <RangeSwitch
          ranges={RANGES}
          value={{ id: RANGE_OF[days] }}
          onChange={(id) => setRange(daysOf(id) === DEFAULT_HISTORY_DAYS ? null : id)}
          label={t('repos.open.history.range')}
          testId="open-pulls.history.range"
        />
        <Info topic={title} testId="open-pulls.history.info">
          <span data-testid="open-pulls.history.intro">{t('repos.open.history.intro')}</span>
          {person !== null && (
            <span data-testid="open-pulls.history.person-note"> {t('repos.open.history.person-note')}</span>
          )}
        </Info>
      </div>
      <ReadState
        read={read}
        failed="repos.open.history.failed"
        loading="repos.open.history.loading"
        testId="open-pulls.history"
      />
      {answer !== null && answer.firstAt === null && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.empty">
          {t('repos.open.history.empty')}
        </p>
      )}
      {answer !== null && answer.firstAt !== null && answer.latestAt !== null && (
        <p className="text-xs text-gray-600">
          <span data-testid="open-pulls.history.freshness">
            {t('repos.open.history.freshness', { at: time(answer.latestAt), since: time(answer.firstAt) })}
          </span>
          {gaps > 0 && complete.length > 0 && (
            <>
              <span aria-hidden="true"> · </span>
              <span data-testid="open-pulls.history.gaps">
                {t('repos.open.history.gaps', { count: count(gaps), total: count(answer.points.length) })}
              </span>
            </>
          )}
        </p>
      )}
      {age !== null && answer !== null && answer.ageSince !== undefined && absent > 0 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.age-gap">
          {answer.ageSince === null
            ? t('repos.open.history.age.none')
            : t('repos.open.history.age.since', { at: time(answer.ageSince) })}
        </p>
      )}
      {newest !== undefined && complete.length > 0 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.coverage" data-repos={newest.repos}>
          {t('repos.open.history.coverage.newest', { count: count(newest.repos), at: time(newest.at) })}
        </p>
      )}
      {stale && (
        <p className="text-sm text-amber-900" role="status" data-testid="open-pulls.history.stale">
          {t('repos.open.history.stale')}
        </p>
      )}
      {answer !== null && answer.firstAt !== null && complete.length === 0 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.none-complete">
          {t('repos.open.history.none-complete')}
        </p>
      )}
      {/* the whole history is one snapshot only when the answer holds one slot: the hub starts the points at the later
          of the window's start and the first snapshot and ends them at the newest slot */}
      {answer !== null && answer.points.length === 1 && complete.length === 1 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.one">
          {t('repos.open.history.one', { count: count(complete[0]!.open!), at: time(complete[0]!.at) })}
        </p>
      )}
      {answer !== null && data !== null && complete.length > 0 && answer.points.length > 1 && (
        <Chart
          id="open-pulls-history"
          title={title}
          data={data}
          labels={[t('repos.open.history.series')]}
          format={count}
          formatAxis={wholeCounts(count)}
          formatTime={(seconds) => `${units.time(seconds * 1000)}${mark(seconds * 1000)}`}
          formatTick={units.tick}
          // a count between two gaps is a dot, never invisible
          isolated
        />
      )}
    </section>
  );
}
