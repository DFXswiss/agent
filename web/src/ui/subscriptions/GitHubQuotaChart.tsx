// The chart "GitHub quota" of the card "Model availability" (06-web.md section 4.0; the owner's order of 2026-12-27),
// below the token use and in the look of "Net free over time": the share of the hourly GitHub quota left over the
// section's period, one line per App installation and account with its name (`core/platform/github-quota.ts`). Above the
// lines one row: how much the scarcest identity has left now and when its quota is full again, and how many requests
// were held back in the period. A quota that is used up is a line on the ground of the axis and "0 %" in that row; a
// step without a word of GitHub is a gap. Only for platform admins, whose right the hub's route asks for: nobody else
// sees it or asks for it. Read with the page, when the period changes and every `REFRESH_MS`; loading, a failure with
// "Reload" and the empty state as the token use shows them.
import '../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { dayClock, logTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import { type GitHubQuota, loadGitHubQuota, quotaChart, type QuotaLine } from '../../core/platform/github-quota';
import { requestErrorCode } from '../../core/requests/client';
import { Chart } from '../charts/Chart';
import type { ChartAxis, SeriesToken } from '../charts/types';
import { useNow } from '../countdown/useNow';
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

/** The row above the lines: the scarcest identity now, the requests held back in the period and how many identities
 *  the hub leaves out. */
function Figures({ quota }: { readonly quota: GitHubQuota }) {
  const { t, locale, percent } = useTexts();
  const { scarcest, held, leftOut } = quota;
  const now = scarcest?.now ?? null;
  const clock = useNow(true, REFRESH_MS);
  return (
    <p className="flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1 text-sm text-gray-700">
      {scarcest === null || now === null ? (
        <span data-testid="subscriptions.github.none">{t('subscriptions.github.none')}</span>
      ) : (
        <>
          <strong
            className={`text-lg font-bold ${now.percent === 0 ? 'text-red-800' : 'text-gray-900'}`}
            data-testid="subscriptions.github.now"
          >
            {t('subscriptions.github.now', { percent: percent(now.percent) })}
          </strong>
          <span data-testid="subscriptions.github.scarcest">
            {t('subscriptions.github.scarcest', {
              name: quotaName(t, scarcest),
              time: dayClock(now.resetAt, { locale, timeZone: localTimeZone(), now: clock }),
            })}
          </span>
        </>
      )}
      <span data-testid="subscriptions.github.held">
        {t('subscriptions.github.held', { n: formatNumber(held, locale) })}
      </span>
      {leftOut > 0 && (
        <span data-testid="subscriptions.github.left-out">
          {t('subscriptions.github.left-out', { n: formatNumber(leftOut, locale) })}
        </span>
      )}
    </p>
  );
}

/** The chart (module comment); nothing for a reader who is no platform admin. */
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
  const data = useMemo(() => (read === null ? null : quotaChart(read)), [read]);
  if (!on) return null;
  const title = t('subscriptions.github.title');
  return (
    <section
      className="flex min-w-0 flex-col gap-2"
      aria-label={title}
      data-testid="subscriptions.github"
      data-range={range}
    >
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
          <Chart
            id="github-quota"
            title={title}
            info={<ChartInfo title={title} text={t('subscriptions.github.note')} testId="subscriptions.github.note" />}
            quietTable
            fullSpark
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
