// The course of the open pull requests over time (ADR-1516 section 17), below the bars of the page "Pull Requests" and
// lower than they are, on the former landing page below its heading: an absolute stock at each time, never creations or
// merges (`GET /v1/orgs/{org}/pulls/open-history`, `core/repos/openHistory.ts`).
//
// - It counts exactly what the total beside it counts: the caller reads both at once (`openView.ts`) and hands over the
//   read of the course and its age, and the last point is that total.
// - The window is 24 hours, 7 or 30 days (`?history=`, default 30 days), with the monitoring's range switch. It is the
//   one choice of the chart alone: the rest of the page has no window.
// - With a person one sentence says for whom a pull request counts in the past.
// - While the hub works out the past, for example after another repository began to count, the page says so and draws no
//   line; the live frame `pulls` brings the line once it is there. Where GitHub gives the hub no usable answer for that
//   past, or the hub's budget of requests to GitHub holds its read, the page says so and since when. It says the same
//   beside a line whose newest check at GitHub does not succeed.
// - Where the line ended at another number than the total with every try, it says so with "Reload" instead of a line.
// - The shared chart (`ui/charts/Chart`): the full width of its card (ADR-3670, ADR-3757), no legend, because the title
//   names the one line, and "Data table" as the accessible alternative, in sight once it has the keyboard focus. It is
//   the compact card of the start page, so the page keeps the height of calm rule C2 on a phone.
import '../../../core/i18n/lazy/pulls';
import '../../../core/i18n/lazy/repos';
import { useMemo } from 'react';
import { formatNumber } from '../../../core/i18n';
import type { Range } from '../../../core/monitoring/series';
import type { AgeChoice } from '../../../core/pulls/age';
import { DEFAULT_HISTORY_DAYS, HISTORY_DAYS, historyChartData } from '../../../core/repos/openHistory';
import { Info } from '../../calm/Info';
import { FailedLine, ReadState } from '../../calm/ReadState';
import { useQueryParam } from '../../calm/useQuery';
import { Chart } from '../../charts/Chart';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useI18n } from '../../i18n';
import { useUnits } from '../monitoring/units';
import { usePersonChoice } from './filters';
import { usePersonLabel } from './OpenPullsScreen';
import { daysOf, HISTORY_KEY, type OpenHistoryRead, RANGE_OF } from './openView';

/** The height of the plot on a wide screen: lower than the bars above it. */
const PLOT_HEIGHT = 140;

const RANGES: readonly Range[] = HISTORY_DAYS.map((days) => ({ id: RANGE_OF[days] }));

/** A label of the value axis: whole pull requests only, so the axis names no fraction between two counts and no
 *  value below zero. */
export const wholeCounts =
  (format: (value: number) => string) =>
  (value: number): string =>
    Number.isInteger(value) && value >= 0 ? format(value) : '';

/** The chart with its states (module comment). `age` is the age the course and the page's total are read for. */
export function OpenPullHistory({
  org,
  age,
  read,
}: {
  readonly org: string;
  readonly age: AgeChoice | null;
  readonly read: OpenHistoryRead;
}) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const nameOf = usePersonLabel(org);
  const [range, setRange] = useQueryParam(HISTORY_KEY);
  const days = daysOf(range);
  const { choice, person } = usePersonChoice();
  const answer = read.answer;
  const data = useMemo(() => (answer?.state === 'ready' ? historyChartData(answer) : null), [answer]);
  const count = (value: number) => formatNumber(value, locale);
  // the filter in the words of the total beside it
  const title = [
    t('repos.open.history.title'),
    ...(choice === '' ? [] : [nameOf(choice)]),
    ...(age === null ? [] : [t(`pulls.one.age.${age}`)]),
  ].join(' · ');
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      aria-label={title}
      data-testid="open-pulls.history"
      data-days={days}
      data-person={person ?? ''}
      data-age={age ?? ''}
      data-state={answer?.state ?? ''}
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
        </Info>
      </div>
      {read.unsettled ? (
        <FailedLine
          reload={read.reload}
          code="unsettled"
          text={t('repos.open.history.unsettled')}
          again="app.error.reload"
          testId="open-pulls.history.unsettled"
          againId="open-pulls.history.reload"
        />
      ) : (
        <ReadState
          read={read}
          failed="repos.open.history.failed"
          loading="repos.open.history.loading"
          testId="open-pulls.history"
        />
      )}
      {answer !== null && answer.state !== 'ready' && (
        <p className="text-sm text-gray-700" role="status" data-testid={`open-pulls.history.${answer.state}`}>
          {t(answer.state === 'building' ? 'repos.open.history.building' : 'repos.open.history.none')}
          {answer.failedSince !== null && (
            <span className="block" data-testid="open-pulls.history.building-failed">
              {t('repos.open.history.building-failed', { time: units.time(answer.failedSince) })}
            </span>
          )}
          {answer.heldSince !== null && (
            <span className="block" data-testid="open-pulls.history.building-held">
              {t('repos.open.history.building-held', { time: units.time(answer.heldSince) })}
            </span>
          )}
        </p>
      )}
      {answer?.state === 'ready' && (answer.failedSince !== null || answer.heldSince !== null) && (
        <p className="text-sm text-yellow-800" role="status" data-testid="open-pulls.history.unchecked">
          {answer.failedSince !== null && (
            <span className="block" data-testid="open-pulls.history.ready-failed">
              {t('repos.open.history.ready-failed', { time: units.time(answer.failedSince) })}
            </span>
          )}
          {answer.heldSince !== null && (
            <span className="block" data-testid="open-pulls.history.ready-held">
              {t('repos.open.history.ready-held', { time: units.time(answer.heldSince) })}
            </span>
          )}
        </p>
      )}
      {data !== null && person !== null && (
        <p className="text-sm text-gray-700" data-testid="open-pulls.history.person-note">
          {t('repos.open.history.person-note')}
        </p>
      )}
      {data !== null && (
        <Chart
          id="open-pulls-history"
          title={title}
          data={data}
          labels={[t('repos.open.history.series')]}
          format={count}
          formatAxis={wholeCounts(count)}
          formatTime={(seconds) => units.time(seconds * 1000)}
          formatTick={units.tick}
          height={PLOT_HEIGHT}
          legend={false}
          compact
          quietTable
        />
      )}
    </section>
  );
}
