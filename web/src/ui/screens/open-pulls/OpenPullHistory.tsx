// The chart at the top of the Pull Requests page while the one page is off (ADR-1516 sections 8 and 16; the one page
// shows none until its past counts what the page's filter says): how many pull requests were open at each time -
// an absolute stock, never creations, merges or net changes - in the repositories of the organization's overview setting,
// from the hub's own snapshots (`GET /v1/orgs/{org}/pulls/open-history`, `core/repos/openHistory.ts`).
//
// - Everyone, or with a chosen person (the responsible-person filter of the page, `filters.ts`) the hub's figures of that person within the chosen workgroup. The page
//   attributes nothing itself: no GitHub author and no person of today.
// - The title and the legend name what the points count - the person, the workgroup and the age - as the hub's answer
//   names it (`counts`), never as the page asked for it.
// - The window is 24 hours, 7 or 30 days (`?history=`, default 30 days), with the monitoring's range switch.
// - The shared chart of the monitoring (`ui/charts/Chart`): a time axis, a localized tooltip of date and count, below
//   the wide breakpoint the drawing across the card with its value and time range (ADR-3670), the theme's colours in light and dark, and "Data table" as the accessible alternative. A
//   partial or missing slot is null: the line breaks there, never a zero and never a line across a gap.
// - Honest states: reading, a failed read with "Reload", no snapshot yet, one snapshot (its figure in a sentence, no
//   line), no complete slot in the window; beside the chart the freshness (the newest snapshot and since when the hub
//   takes them) and how many slots are gaps. A newest snapshot that is out of date is said. A history of one single
//   snapshot is a sentence; every other window with a complete slot is the chart, a count between gaps as a dot. How
//   many slots there are, are complete, are gaps or are from before the figures by age, and whether the newest snapshot
//   is out of date, is the hub's answer: the page counts no point and compares no time with a clock of its own.
// - Where the points begin to count another number of repositories (`coverage` of the answer), the slot is marked
//   "{n} repositories from here" in the tooltip and the data table, and the newest such slot is named beside the chart:
//   a step of the line there comes from the repositories. Earlier points stay as the hub took them.
//
// The chart reads again when its window, person or org changes, on "Reload", every five minutes while the page is
// visible and when it becomes visible again (the shared `useFreshReload`); an answer of an older read is dropped.
import '../../../core/i18n/lazy/pulls';
import '../../../core/i18n/lazy/repos';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { logTime } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { Range } from '../../../core/monitoring/series';
import {
  coverageChanges,
  DEFAULT_HISTORY_DAYS,
  HISTORY_DAYS,
  type HistoryDays,
  type HistoryScope,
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
import { AGE_CHOICES } from '../../../core/pulls/age';
import { isGroup, namedPerson } from '../../../core/pulls/filters';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../tasks/hooks';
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
 *  waits for nothing); null for everyone, also for any other value (the hub would refuse it). The two groups without a
 *  person have no history: `OpenPullHistory` shows nothing for them. */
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
  age: string | null,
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

/** What the points of an answer count, in words after the name of the chart: the person, the workgroup and the age the
 *  hub names, each only where it names one; nothing before the first answer. */
function useScopeWords(org: string): (counts: HistoryScope | undefined) => readonly string[] {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return (counts) => {
    if (counts === undefined) return [];
    const age = AGE_CHOICES.find((choice) => choice === counts.age);
    return [
      ...(counts.person === null ? [] : [personName(t, directory, counts.person)]),
      ...(counts.wg === null ? [] : [directory.workgroups.get(counts.wg) ?? t('pulls.wg.unnamed')]),
      ...(age === undefined ? [] : [t(`pulls.one.age.${age}`)]),
    ];
  };
}

/** The chart of the chosen person or of everyone; nothing for a choice the hub keeps no history of (`isGroup`), never the
 *  course of everyone under it. */
export function OpenPullHistory({ org }: { readonly org: string }) {
  const { choice } = usePersonChoice();
  return isGroup(choice) ? null : <History org={org} />;
}

/** The chart with its states (module comment). */
function History({ org }: { readonly org: string }) {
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
  const words = useScopeWords(org)(answer?.counts);
  const title = [t('repos.open.history.title'), ...words].join(' · ');
  // the history is one snapshot only when the window has one slot with a count: the hub starts the slots at the later of
  // the window's start and the first snapshot and ends them at the newest one
  const single = answer !== null && answer.slots === 1 && answer.complete === 1 ? answer.points[0] : undefined;
  // where the points begin to count another number of repositories: the slot says so in the tooltip and the data table,
  // the newest one also stands beside the chart
  const changes = answer === null ? [] : coverageChanges(answer);
  const newest = changes.at(-1);
  const mark = (at: number) => {
    const found = changes.find((item) => item.at === at);
    return found === undefined ? '' : ` · ${t('repos.open.history.coverage', { count: count(found.repos) })}`;
  };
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
          {answer.gaps > 0 && answer.complete > 0 && (
            <>
              <span aria-hidden="true"> · </span>
              <span data-testid="open-pulls.history.gaps">
                {t('repos.open.history.gaps', { count: count(answer.gaps), total: count(answer.slots) })}
              </span>
            </>
          )}
        </p>
      )}
      {/* with an age, the slots from before the hub counted per age are a gap of their own, said once with since when
          the figures exist (ADR-1516 section 11): never a zero, never an estimate */}
      {answer !== null && answer.ageSince !== undefined && answer.absent > 0 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.age-gap">
          {answer.ageSince === null
            ? t('repos.open.history.age.none')
            : t('repos.open.history.age.since', { at: time(answer.ageSince) })}
        </p>
      )}
      {newest !== undefined && answer !== null && answer.complete > 0 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.coverage" data-repos={newest.repos}>
          {t('repos.open.history.coverage.newest', { count: count(newest.repos), at: time(newest.at) })}
        </p>
      )}
      {answer !== null && answer.stale && (
        <p className="text-sm text-amber-900" role="status" data-testid="open-pulls.history.stale">
          {t('repos.open.history.stale')}
        </p>
      )}
      {answer !== null && answer.firstAt !== null && answer.complete === 0 && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.none-complete">
          {t('repos.open.history.none-complete')}
        </p>
      )}
      {single !== undefined && single.open !== null && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.one">
          {t('repos.open.history.one', { count: count(single.open), at: time(single.at) })}
        </p>
      )}
      {answer !== null && data !== null && answer.complete > 0 && answer.slots > 1 && (
        <Chart
          id="open-pulls-history"
          title={title}
          data={data}
          labels={[[t('repos.open.history.series'), ...words].join(' · ')]}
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
