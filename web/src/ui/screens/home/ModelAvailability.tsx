// "Model availability" of Home in the DFX Work design (the prototype's `PROTO.modelAvailability(true)`, README: "Home
// shows the compact workspace figure and trend"), on both start pages: a card with the heading, the time the figures
// stand for (the hub's `at` of the summary, `dayClock`) and "AI subscriptions" in its head, then one compact summary
// row - the free share of "DFX Workspace" in bold with its share bar, how many of its subscriptions are usable now and
// when the next one frees up - and the trend of the last 24 hours as one small line per provider of the workspace
// (the hub's course of the range `24h`; the full chart with its ranges and preview stays on "My subscriptions").
//
// The figures come from the reads "My subscriptions" makes, with the same rights (`useSubscriptionsRead`); no figure of
// its own: the share is the hub's headline, the counts and the release the hub's totals of the category (rule E-58).
// While the reads run the card says "Loading the subscriptions…", a failed read its reason with "Reload", a user
// without a subscription the empty text of that page.
import '../../../core/i18n/lazy/home';
import { useId } from 'react';
import { Link } from 'react-router-dom';
import { dayClock } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { ChartData } from '../../../core/monitoring/series';
import { formatPercent } from '../../../core/monitoring/units';
import { overviewCounts } from '../../../core/subscriptions/overview-view';
import { lineParts } from '../../../core/subscriptions/summary';
import { CARD } from '../../calm/Card';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { useSubscriptionsRead } from '../../subscriptions/NetFree';
import { useTexts } from '../../subscriptions/texts';

/** The range of the trend: the last 24 hours (`HISTORY_RANGES`). */
const TREND_RANGE = '24h';
/** Its length, also the length of the preview beside it. */
const TREND_MS = 24 * 3_600_000;

/** A quiet link among the tools of a card's head (the prototype's "AI subscriptions"). */
const CARD_TOOL =
  'inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';

/**
 * The SVG path of the past of one line in a box of 100 high (0 % at the bottom, 100 % at the top) from its left edge
 * to `right` (100, or 50 beside the preview), "Now" at `right`: each step of the course its share of the width, a
 * value standing until the next measured step and the newest one until now - the hub keeps a sample only where a
 * reading was, so a step without a figure continues the value before it. A line is drawn from its first measured step
 * on, so one reading is a line already; null for a line without any figure.
 */
export function trendPath(values: readonly (number | null)[], right = 100): string | null {
  const width = right / Math.max(values.length, 1);
  let path = '';
  let level: number | null = null;
  values.forEach((value, index) => {
    const next = value === null ? level : round(100 - Math.min(100, Math.max(0, value)));
    if (next === null) return;
    const end = round((index + 1) * width);
    if (path === '') path = `M${round(index * width)} ${next} H${end}`;
    else path += `${next === level ? '' : ` V${next}`} H${end}`;
    level = next;
  });
  return path === '' ? null : path;
}

const round = (value: number): number => Math.round(value * 100) / 100;

/** The SVG path of the preview of one line (the hub's `ahead`, how it recovers without further use) as the prototype
 *  draws it: steps from now at the middle of the box to the end of the preview at its right edge, each value held until
 *  the next point; null for a line without any value ahead. */
export function aheadPath(
  x: readonly number[],
  values: readonly (number | null)[],
  from: number,
  to: number,
): string | null {
  const span = to - from;
  if (span <= 0) return null;
  const at = (time: number) => round(50 + (50 * Math.min(Math.max(time - from, 0), span)) / span);
  const level = (value: number) => round(100 - Math.min(100, Math.max(0, value)));
  let path = '';
  values.forEach((value, index) => {
    // a point after the end of the box is not drawn (the preview of 7 days cut to the 24 hours shown)
    if (value === null || x[index]! > to) return;
    path += path === '' ? `M${at(x[index]!)} ${level(value)}` : ` H${at(x[index]!)} V${level(value)}`;
  });
  return path === '' ? null : `${path} H100`;
}

/** The lines of "DFX Workspace" in the course (one per provider). */
const workspaceLines = (history: ChartData | null) =>
  history === null ? [] : history.series.filter((series) => lineParts(series.metric).category === 'workspace');

/** The reads of the card (the page makes them once: the start page of net free also follows a locked session). */
export const useAvailabilityRead = () => useSubscriptionsRead(TREND_RANGE, false);

export function ModelAvailability({
  state,
  testId = 'home.availability',
}: {
  readonly state: ReturnType<typeof useAvailabilityRead>;
  readonly testId?: string;
}) {
  const { t, locale } = useTexts();
  const titleId = useId();
  const { page, now } = state;
  const at = page === null ? null : (state.read.summary?.at ?? null);
  const timeZone = localTimeZone();
  const workspace = page === null ? null : overviewCounts(page.entries, page.variant, page.asking).workspace;
  const headline = workspace?.headline ?? null;
  // the course of only some of its pages (SUB-COURSE-PAGED), or one the hub still prepares (SUB-COURSE-PREPARED), is no
  // trend yet: the card draws the past once it is complete
  const course = page?.variant.historyPage ?? null;
  const complete = course === null || (course.next === null && course.prepared);
  const history = page !== null && complete && state.read.range === TREND_RANGE ? page.variant.history : null;
  const lines = workspaceLines(history);
  // with the hub's preview the past takes the left half of the box and the preview the right half, "Now" in the
  // middle (the prototype's `quotaCourse(…, preview)`); without it the past takes the whole width
  // the preview of the range the hub sends with the course (`ahead`), else the first 24 hours of the preview of 7 days
  // every summary carries (`preview`: a hub or a fresh workspace without a course of the range still has it)
  const ranged = page !== null && state.read.range === TREND_RANGE ? page.variant.ahead : null;
  const ahead = ranged ?? page?.variant.preview ?? null;
  const aheadEnd = ahead === null ? 0 : ranged !== null ? ahead.to : ahead.from + TREND_MS;
  const aheadPaths =
    ahead === null
      ? []
      : [...ahead.lines.entries()]
          .filter(([key]) => lineParts(key).category === 'workspace')
          .map(([, values]) => aheadPath(ahead.x, values, ahead.from, aheadEnd))
          .filter((path): path is string => path !== null);
  const half = aheadPaths.length > 0;
  const paths = lines
    .map((series) => trendPath(series.values, half ? 50 : 100))
    .filter((path): path is string => path !== null);
  const first = history?.x[0] ?? null;
  // the trend stands with any line of the past or of the preview (a fresh workspace may have the preview alone)
  const drawn = paths.length > 0 || aheadPaths.length > 0;
  const clock = (unixMs: number) => dayClock(unixMs, { locale, timeZone, now });
  return (
    <section className={`${CARD} flex flex-col`} aria-labelledby={titleId} data-testid={testId}>
      <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-2 px-4 pb-2 pt-4">
        <h2 id={titleId} className="min-w-0 text-lg font-bold tracking-tight">
          {t('subscriptions.availability')}
        </h2>
        {/* the time the figures stand for (the prototype's `quotaClock(0)`) */}
        {at !== null && (
          <time
            className="font-mono text-xs text-gray-500"
            dateTime={new Date(at).toISOString()}
            data-testid={`${testId}.at`}
          >
            {clock(at)}
          </time>
        )}
        <span className="ml-auto flex items-center gap-2">
          <Link className={CARD_TOOL} to="/subscriptions" data-testid={`${testId}.subscriptions`}>
            {t('shell.category.ai')}
          </Link>
        </span>
      </div>
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <SubscriptionsLoadState {...state.load} />
        {page !== null && page.entries.size === 0 && (
          <p className="text-sm text-gray-700" data-testid={`${testId}.empty`}>
            {t('subscriptions.empty')}
          </p>
        )}
        {page !== null && page.entries.size > 0 && (
          <>
            {/* the prototype's `quota-summary`: the share in bold with its bar, then the counts and the release */}
            <div
              className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700"
              data-testid={`${testId}.summary`}
            >
              {headline === null ? (
                <span data-testid={`${testId}.none`}>{t('home.availability.none')}</span>
              ) : (
                <>
                  <strong
                    className="text-[26px] font-bold leading-8 tracking-tight text-gray-900"
                    data-testid={`${testId}.free`}
                  >
                    {t('home.availability.free', { percent: formatPercent(headline.freePercent / 100, locale) })}
                  </strong>
                  <ShareBar percent={headline.freePercent} />
                </>
              )}
              {workspace !== null && workspace.counted > 0 && (
                <span data-testid={`${testId}.usable`}>
                  {t('home.availability.usable', {
                    n: formatNumber(workspace.usable, locale),
                    total: formatNumber(workspace.counted, locale),
                  })}
                </span>
              )}
              {workspace?.nextRelease != null && (
                <span data-testid={`${testId}.release`}>
                  {t('home.availability.release', { time: clock(workspace.nextRelease) })}
                </span>
              )}
            </div>
            {drawn && (
              // the trend of the last 24 hours and, with the hub's preview, of the next 24 hours dashed: the
              // prototype's `quota-course` with its `quota-axis`
              <figure
                className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-1"
                data-testid={`${testId}.trend`}
              >
                <span
                  className="flex h-12 flex-col justify-between text-right font-mono text-[10px] leading-none text-gray-500"
                  aria-hidden="true"
                >
                  <span>100%</span>
                  <span>0</span>
                </span>
                <svg
                  viewBox="0 0 100 100"
                  preserveAspectRatio="none"
                  className="h-12 w-full overflow-visible"
                  role="img"
                  aria-label={t('home.availability.trend', {
                    percent: headline === null ? '–' : formatPercent(headline.freePercent / 100, locale),
                  })}
                >
                  <path
                    d={`M0 0 H100 M0 100 H100${half ? ' M50 0 V100' : ''}`}
                    className="stroke-gray-200"
                    strokeWidth="1"
                    vectorEffect="non-scaling-stroke"
                    fill="none"
                  />
                  {/* every provider's line of the past as one path (each line its own subpath, `M`), and every line
                      of the preview as one dashed path: a drawing, no list of rows */}
                  {paths.length > 0 && (
                    <path
                      d={paths.join(' ')}
                      className="text-blue-700"
                      stroke="currentColor"
                      strokeWidth="2"
                      vectorEffect="non-scaling-stroke"
                      fill="none"
                      data-testid={`${testId}.trend.line`}
                      data-lines={paths.length}
                    />
                  )}
                  {aheadPaths.length > 0 && (
                    <path
                      d={aheadPaths.join(' ')}
                      className="text-blue-700"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeDasharray="4 3"
                      vectorEffect="non-scaling-stroke"
                      fill="none"
                      data-testid={`${testId}.trend.ahead`}
                      data-lines={aheadPaths.length}
                    />
                  )}
                </svg>
                <figcaption
                  className="col-start-2 flex justify-between font-mono text-[10px] text-gray-500"
                  aria-hidden="true"
                >
                  {/* the start of the range: the course's first step, else 24 hours before the hub's now */}
                  <span>{clock(first === null ? (at ?? now) - TREND_MS : first * 1000)}</span>
                  <span>{t('subscriptions.preview.now')}</span>
                  {half && <span>{t('home.availability.ahead')}</span>}
                </figcaption>
              </figure>
            )}
          </>
        )}
      </div>
    </section>
  );
}

/** The share bar of the prototype (`PROTO.shareBar`): the free part of a thin track, its width the share. */
function ShareBar({ percent }: { readonly percent: number }) {
  const width = Math.min(100, Math.max(0, percent));
  return (
    <span className="inline-flex h-1.5 w-60 max-w-full overflow-hidden rounded bg-gray-200" aria-hidden="true">
      <span className={width === 0 ? 'bg-red-700' : 'bg-blue-700'} style={{ width: `${width}%` }} />
    </span>
  );
}
