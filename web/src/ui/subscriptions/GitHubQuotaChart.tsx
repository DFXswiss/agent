// The section "GitHub quota" of the card "Model availability" (06-web.md section 4.0; the owner's orders of 2026-12-27
// and 2026-12-28), a block of its own below the token use. At its top left the large figure of "Model availability": the
// share of the hourly GitHub quota of all identities together that is free now, beside it how many identities are
// usable, when the scarcest one is full again and how many requests were held back in the period; below it one row per
// identity with its free share and the time until its reset (the exact time on demand, C7), the scarcest first (ten, the
// others on `/o/:org/github-quota`); then the chart of the free share over the section's period, one line per identity
// with its name (`core/platform/github-quota.ts`). Rows and lines stand in the order the hub gives them. Every figure is
// a free share, never a used one. Where the hub's kept figures are not the current ones, the section says so in words in
// place of the figure (`QuotaNote`), never a share and never that nothing runs. A quota that is used up is a line on
// the ground of the axis and "0 %" in its row; a step without a word of GitHub is a gap, an identity without a live
// window says so in words. Only for platform admins, whose right the hub's route asks for: nobody else sees it or asks
// for it. Read with the page, when the period changes, every `REFRESH_MS` and when the hub's figures end; loading, a
// failure with "Reload" and the empty state as the token use shows them.
import '../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { logTime } from '../../core/calm/time';
import { formatNumber, localTimeZone } from '../../core/i18n';
import {
  type GitHubQuota,
  type Kept,
  type KeptState,
  loadGitHubQuota,
  loadQuotaIdentities,
  quotaChart,
  type QuotaIdentity,
  type QuotaRowItem,
  type QuotaSort,
} from '../../core/platform/github-quota';
import { requestErrorCode } from '../../core/requests/client';
import { FREE_ROW, FreeShare, freeTone, ShareBar } from '../calm/FreeShare';
import { Overview, OverviewList } from '../calm/Overview';
import { TimeSentence } from '../calm/TimeSentence';
import { Chart } from '../charts/Chart';
import type { ChartAxis, SeriesToken } from '../charts/types';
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

/** How soon figures the hub is about to work out anew are read again: its job runs every ten seconds. */
export const RENEW_MS = 10_000;
/** How long before the hub's figures stop being the current ones they are read again: a pass of its job has mostly
 *  renewed them by then, so the figure stays in its place. */
export const AHEAD_MS = 5_000;

/** What `load` reads, at once and every `REFRESH_MS` while `on` (the reader is a platform admin), sooner while the hub
 *  works its figures out anew. At the moment the hub names as their end (`kept.until`) they are no longer the current
 *  ones: the figure goes at once, the state the hub names for it stands there (`kept.then`), and it is read again. These
 *  reads may overlap, and no one waits for another, so none delays the end: what a read brings that began before the
 *  newest one answered is left out. `load` is a stable function; its answer stands under `range`, so the list stays
 *  while only its order changes and another period never shows the figures of this one. */
function useQuotaRead<T extends { readonly kept: Kept }>(on: boolean, range: string, load: () => Promise<T>) {
  const [found, setFound] = useState<{ readonly range: string; readonly answer: T } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!on) return;
    let live = true;
    let soon: ReturnType<typeof setTimeout> | undefined;
    let end: ReturnType<typeof setTimeout> | undefined;
    const settle = () => {
      clearTimeout(soon);
      clearTimeout(end);
    };
    const readIn = (delay: number) => {
      soon = setTimeout(() => void read(), delay);
    };
    /** The answer from the end of its state on: in the one the hub names as the next. */
    const outdate = (answer: T, then: KeptState) =>
      setFound({ range, answer: { ...answer, kept: { ...answer.kept, state: then } } });
    let begun = 0;
    let answered = 0;
    /** Whether the read `number` is the newest one that came back; from then on none before it counts. */
    const newest = (number: number) => {
      if (!live || number < answered) return false;
      answered = number;
      settle();
      return true;
    };
    const read = () => {
      begun += 1;
      const number = begun;
      return load().then(
        (answer) => {
          if (!newest(number)) return;
          setFound({ range, answer });
          setError(null);
          const { state, until, then } = answer.kept;
          if (until === null || then === null) return;
          const left = until - Date.now();
          if (left <= 0) {
            outdate(answer, then); // it ended while its pages were read
            readIn(RENEW_MS);
            return;
          }
          if (state === 'renewing') readIn(RENEW_MS);
          else if (left > AHEAD_MS) readIn(left - AHEAD_MS);
          // whatever is read before it, `renewing` ends at its time as every other state does
          end = setTimeout(() => {
            outdate(answer, then);
            void read();
          }, left);
        },
        (failure: unknown) => {
          if (!newest(number)) return;
          // figures of an earlier read never stand as the current ones, above all not after the right is gone
          setFound(null);
          setError(requestErrorCode(failure));
        },
      );
    };
    void read();
    const timer = setInterval(() => void read(), REFRESH_MS);
    return () => {
      live = false;
      clearInterval(timer);
      settle();
    };
  }, [on, range, load, round]);
  const reload = useCallback(() => {
    setError(null);
    setRound((value) => value + 1);
  }, []);
  return { on, range, read: on && found !== null && found.range === range ? found.answer : null, error, reload };
}

/** The quota of the period `range` with the first rows. */
export function useGitHubQuota(on: boolean, range: string) {
  const { app } = useAppEnv();
  const load = useCallback(() => loadGitHubQuota(app.tasks, range), [app, range]);
  return useQuotaRead(on, range, load);
}

export type GitHubQuotaState = ReturnType<typeof useGitHubQuota>;

/** Every identity of the period `range` in the order `sort` of the hub. */
export function useQuotaIdentities(on: boolean, range: string, sort: QuotaSort) {
  const { app } = useAppEnv();
  const load = useCallback(() => loadQuotaIdentities(app.tasks, range, sort), [app, range, sort]);
  return useQuotaRead(on, range, load);
}

/** The name of an identity: the account an App is installed on with the App, the account itself; what the hub does not
 *  know is named by its kind with the number GitHub gives it. */
export function quotaName(
  t: ReturnType<typeof useTexts>['t'],
  { identity, kind, app, account }: QuotaIdentity,
): string {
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

/** That the hub's kept figures are not the current ones, and since when; nothing while they are, and while the hub
 *  confirms that no identity has a live window. */
export function QuotaNote({ kept: { state, asOf } }: { readonly kept: Kept }) {
  const { t } = useTexts();
  if (state === 'current' || state === 'none') return null;
  return (
    <p className="text-sm text-gray-700" data-testid="subscriptions.github.outdated" data-state={state}>
      {state === 'renewing' ? (
        t('subscriptions.github.renewing')
      ) : asOf === null ? (
        t('subscriptions.github.behind.never')
      ) : (
        <TimeSentence
          text={(time) => t('subscriptions.github.behind', { time })}
          at={asOf}
          testId="subscriptions.github.outdated.time"
        />
      )}
    </p>
  );
}

/** The large figure of all identities together and what stands beside it (the hub's kept figures). */
function Figures({ quota: { free, held, kept } }: { readonly quota: GitHubQuota }) {
  const { t, locale, percent } = useTexts();
  return (
    <div className={FREE_ROW} data-testid="subscriptions.github.summary">
      {free !== null && kept.state === 'current' ? (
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
            <TimeSentence
              text={(time) => t('subscriptions.github.scarcest', { time })}
              at={free.resetAt}
              variant="until"
              testId="subscriptions.github.scarcest.time"
            />
          </span>
        </>
      ) : kept.state === 'none' ? (
        <span data-testid="subscriptions.github.none">{t('subscriptions.github.none')}</span>
      ) : (
        <QuotaNote kept={kept} />
      )}
      <span data-testid="subscriptions.github.held">
        {t('subscriptions.github.held', { n: formatNumber(held, locale) })}
      </span>
    </div>
  );
}

/** One identity: its name, its free share as a bar and a number (at 0 the bar is empty and the number red, as the large
 *  one), and the time until it is full again, the exact one on demand; without a live window that sentence instead of a
 *  number. On a phone the bar and the reset stand below the name and the number. */
export function QuotaRow({ item }: RowProps<QuotaRowItem>) {
  const { t, percent } = useTexts();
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
    <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1 text-sm sm:grid-cols-[minmax(0,1fr)_minmax(0,12rem)_6rem_14rem]">
      {name}
      <strong
        className={`text-right font-bold tabular-nums sm:order-1 ${freeTone(now.percent)}`}
        data-testid="subscriptions.github.row.free"
      >
        {t('subscriptions.github.now', { percent: percent(now.percent) })}
      </strong>
      <ShareBar percent={now.percent} width="w-full" testId="subscriptions.github.row.bar" />
      <span className="text-right text-gray-600 sm:order-2" data-testid="subscriptions.github.row.reset">
        <TimeSentence
          text={(time) => t('subscriptions.github.row.reset', { time })}
          at={now.resetAt}
          variant="until"
          testId="subscriptions.github.row.reset.time"
        />
      </span>
    </div>
  );
}

export const quotaKey = (item: QuotaIdentity): string => item.identity;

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
          {read.overview.identities.length > 0 && (
            <Overview
              testId="subscriptions.github.rows"
              more={read.overview.more}
              allTo={quotaPath(org)}
              filters={{ range }}
            >
              <OverviewList
                items={read.overview.identities}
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
