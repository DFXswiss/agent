// The section "GitHub quota" of the card "Model availability" (06-web.md section 4.0; the owner's orders of 2026-12-27
// and 2026-12-28), a block of its own below the token use. At its top left the large figure of "Model availability": the
// share of the hourly GitHub quota of all identities together that is free now, beside it how many identities are
// usable, when the scarcest one is full again and how many requests were held back in the period; below it one row per
// identity with its free share and its reset, the scarcest first (ten, the others on `/o/:org/github-quota`); then the
// chart of the free share over the section's period, one line per identity with its name
// (`core/platform/github-quota.ts`). Every figure is a free share, never a used one. A quota that is used up is a line on
// the ground of the axis and "0 %" in its row; a step without a word of GitHub is a gap, an identity without a live
// window says so in words. Only for platform admins, whose right the hub's route asks for: nobody else sees it or asks
// for it. Read with the page, when the period changes and every `REFRESH_MS`; loading, a failure with "Reload" and the
// empty state as the token use shows them.
import '../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { dayClock, logTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import {
  type GitHubQuota,
  loadGitHubQuota,
  quotaChart,
  type QuotaLine,
  scarcestFirst,
} from '../../core/platform/github-quota';
import { requestErrorCode } from '../../core/requests/client';
import { FREE_ROW, FreeShare, freeTone } from '../calm/FreeShare';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { Chart } from '../charts/Chart';
import type { ChartAxis, SeriesToken } from '../charts/types';
import { useNow } from '../countdown/useNow';
import type { RowProps } from '../lists/WindowedList';
import { useUnits } from '../screens/monitoring/units';
import { useAppEnv } from '../shell/context';
import { ChartInfo } from './FreeChart';
import { useTexts } from './texts';
import { REFRESH_MS } from './useSubscriptions';

/** The top of the axis: a share in percent. */
const TOP = 100;
/** The colours the other charts cycle: with more lines the chart names its own (`QUOTA_PALETTE`). */
const SERIES = 4;
/** The colours of many identities, each distinct from the others and none of a status; more lines than these are dashed
 *  (`seriesDash`). */
export const QUOTA_PALETTE: readonly SeriesToken[] = [
  { name: 'chart-series-1', light: '#1d4ed8' },
  { name: 'chart-series-2', light: '#b45309' },
  { name: 'chart-series-3', light: '#047857' },
  { name: 'chart-series-4', light: '#7c3aed' },
  { name: 'chart-series-5', light: '#0e7490' },
  { name: 'chart-series-6', light: '#be185d' },
  { name: 'text-subtle', light: '#5f6b7a' },
  { name: 'chart-now', light: '#111827' },
];

/** The quota of the period `range`, read at once and every `REFRESH_MS` while `on` (the reader is a platform admin). */
export function useGitHubQuota(on: boolean, range: string) {
  const { app } = useAppEnv();
  const [found, setFound] = useState<{ readonly range: string; readonly quota: GitHubQuota } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!on) return;
    let live = true;
    const read = () =>
      loadGitHubQuota(app.tasks, range).then(
        (quota) => {
          if (!live) return;
          setFound({ range, quota });
          setError(null);
        },
        (failure: unknown) => {
          if (!live) return;
          // figures of an earlier read never stand as the current ones, above all not after the right is gone
          setFound(null);
          setError(requestErrorCode(failure));
        },
      );
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
      setFound(null);
    };
  }, [app, on, range, round]);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  return { on, range, read: found !== null && found.range === range ? found.quota : null, error, reload };
}

export type GitHubQuotaState = ReturnType<typeof useGitHubQuota>;

/** The name of an identity: the account an App is installed on with the App, the account itself; what the hub does not
 *  know is named by its kind with the number GitHub gives it. */
export function quotaName(t: ReturnType<typeof useTexts>['t'], { identity, kind, app, account }: QuotaLine): string {
  const id = identity.slice(identity.indexOf(':') + 1);
  if (kind === 'installation') {
    if (app === null) return t('subscriptions.github.name.installation.unknown', { id });
    return account === null
      ? t('subscriptions.github.name.installation.app', { app, id })
      : t('subscriptions.github.name.installation', { app, account });
  }
  if (kind === 'app')
    return app === null
      ? t('subscriptions.github.name.app.unknown', { id })
      : t('subscriptions.github.name.app', { app });
  if (kind === 'account')
    return account === null
      ? t('subscriptions.github.name.account.unknown', { id })
      : t('subscriptions.github.name.account', { account });
  return t('subscriptions.github.name.key', { id: id.slice(0, 6) });
}

/** The page with every row, below Home. */
export const quotaPath = (org: string): string => `/o/${encodeURIComponent(org)}/github-quota`;

/** The time a quota is full again, as the time of day ("14:05", with the day when it is not today). */
function useResetClock(): (at: number) => string {
  const { locale } = useTexts();
  const now = useNow(true, REFRESH_MS);
  return (at) => dayClock(at, { locale, timeZone: localTimeZone(), now });
}

/** The (i) of the figure and the rows: what counts as free and as usable. */
export function QuotaInfo() {
  const { t } = useTexts();
  return (
    <ChartInfo
      title={t('subscriptions.github.info.title')}
      text={t('subscriptions.github.info')}
      testId="subscriptions.github.info"
    />
  );
}

/** The large figure of all identities together and what stands beside it (the hub's kept figures). */
function Figures({ quota: { free, held } }: { readonly quota: GitHubQuota }) {
  const { t, locale, percent } = useTexts();
  const clock = useResetClock();
  return (
    <div className={FREE_ROW} data-testid="subscriptions.github.summary">
      {free === null ? (
        <span data-testid="subscriptions.github.none">{t('subscriptions.github.none')}</span>
      ) : (
        <>
          <FreeShare
            text={t('subscriptions.github.now', { percent: percent(free.percent) })}
            percent={free.percent}
            testId="subscriptions.github.free"
          />
          <span data-testid="subscriptions.github.usable">
            {t('subscriptions.github.usable', {
              n: formatNumber(free.usable, locale),
              total: formatNumber(free.live, locale),
            })}
          </span>
          <span data-testid="subscriptions.github.scarcest">
            {t('subscriptions.github.scarcest', { time: clock(free.resetAt) })}
          </span>
        </>
      )}
      <span data-testid="subscriptions.github.held">
        {t('subscriptions.github.held', { n: formatNumber(held, locale) })}
      </span>
    </div>
  );
}

/** The bar of a row, as the one beside the large figure (`FreeShare`) but as wide as its cell; the hub's share is always
 *  0 to 100. At 0 it is empty and the figure of the row is red, as the large one. */
const RowBar = ({ percent }: { readonly percent: number }) => (
  <span className="inline-flex h-1.5 w-full overflow-hidden rounded bg-gray-200" aria-hidden="true">
    <span className="bg-blue-700" style={{ width: `${percent}%` }} />
  </span>
);

/** One identity: its name, its free share as a bar and a number, and when it is full again; without a live window
 *  that sentence instead of a number. On a phone the bar and the reset stand below the name and the number. */
export function QuotaRow({ item }: RowProps<QuotaLine>) {
  const { t, percent } = useTexts();
  const clock = useResetClock();
  const { now } = item;
  const name = (
    <span className="min-w-0 break-words text-gray-900" data-testid="subscriptions.github.row.name">
      {quotaName(t, item)}
    </span>
  );
  if (now === null)
    return (
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 text-sm">
        {name}
        <span className="text-gray-600" data-testid="subscriptions.github.row.none">
          {t('subscriptions.github.row.none')}
        </span>
      </div>
    );
  return (
    <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 text-sm sm:grid-cols-[minmax(0,1fr)_minmax(0,12rem)_6rem_12rem]">
      {name}
      <strong
        className={`text-right font-bold tabular-nums sm:order-1 ${freeTone(now.percent)}`}
        data-testid="subscriptions.github.row.free"
      >
        {t('subscriptions.github.now', { percent: percent(now.percent) })}
      </strong>
      <RowBar percent={now.percent} />
      <span className="text-right text-gray-600 sm:order-2" data-testid="subscriptions.github.row.reset">
        {t('subscriptions.github.row.reset', { time: clock(now.resetAt) })}
      </span>
    </div>
  );
}

export const quotaKey = (line: QuotaLine): string => line.identity;

/** The section (module comment); nothing for a reader who is no platform admin. */
export function GitHubQuotaChart({
  state: { on, range, read, error, reload },
  axis,
}: {
  readonly state: GitHubQuotaState;
  /** The time axis of the charts above it (`useCourse`); absent, the period alone. */
  readonly axis?: ChartAxis | undefined;
}) {
  const { t, locale, percent } = useTexts();
  const units = useUnits();
  const { org = '' } = useParams();
  const titleId = useId();
  const data = useMemo(() => (read === null ? null : quotaChart(read)), [read]);
  const rows = useMemo(() => (read === null ? [] : scarcestFirst(read)), [read]);
  if (!on) return null;
  const title = t('subscriptions.github.title');
  const course = t('subscriptions.github.chart');
  return (
    <section
      className="flex min-w-0 flex-col gap-2 border-t border-gray-200 pt-4"
      aria-labelledby={titleId}
      data-testid="subscriptions.github"
      data-range={range}
    >
      <div className="flex min-w-0 items-center gap-1">
        <h3 id={titleId} className="min-w-0 font-bold">
          {title}
        </h3>
        <QuotaInfo />
      </div>
      {error !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="subscriptions.github.failed" data-code={error}>
          {t('monitoring.chart.failed', { title, code: error })}{' '}
          <button
            type="button"
            className="min-h-11 underline"
            onClick={reload}
            data-testid="subscriptions.github.reload"
          >
            {t('subscriptions.reload')}
          </button>
        </p>
      )}
      {read === null || data === null ? (
        error === null && (
          <p className="text-sm text-gray-600" data-testid="subscriptions.github.loading">
            {t('monitoring.chart.loading')}
          </p>
        )
      ) : (
        <>
          <Figures quota={read} />
          {rows.length > 0 && (
            <Overview
              testId="subscriptions.github.rows"
              more={rows.length > OVERVIEW_LIMIT}
              allTo={quotaPath(org)}
              filters={{ range }}
            >
              <OverviewList
                items={rows}
                getKey={quotaKey}
                Row={QuotaRow}
                label={t('subscriptions.github.rows')}
                framed={false}
                testId="subscriptions.github.rows.list"
              />
            </Overview>
          )}
          <Chart
            id="github-quota"
            title={course}
            info={<ChartInfo title={course} text={t('subscriptions.github.note')} testId="subscriptions.github.note" />}
            quietTable
            isolated
            data={data}
            labels={read.lines.map((line) => quotaName(t, line))}
            format={percent}
            formatTime={(seconds) => logTime(seconds * 1000, { locale, timeZone: localTimeZone(), now: Date.now() })}
            formatTick={units.tick}
            yMax={TOP}
            axis={axis}
            palette={read.lines.length > SERIES ? QUOTA_PALETTE : undefined}
          />
        </>
      )}
    </section>
  );
}
