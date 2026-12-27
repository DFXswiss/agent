// "Model availability" of Home in the DFX Work design, on both start pages: a card with the heading, the time the
// figures stand for (the hub's `at` of the summary, `dayClock`) and "AI subscriptions" in its head, then one compact
// summary row - the free share of "DFX Workspace" in bold with its share bar, how many of its subscriptions are usable
// now and when the next one frees up - and (ADR-1189 §11) the two charts of "My subscriptions" one
// below the other over the full width (`NetFreeChart` in its compact form): "Net free over time" and "Token use per
// hour", with one switch of the range and one time axis for both, first the last 24 hours.
//
// The figures come from the reads the list `/subscriptions/all` makes, with the same rights (`useSubscriptionsRead`,
// `useTokenUse`); no figure of its own: the share is the hub's headline, the counts and the release the hub's totals of
// the category (rule E-58). While the reads run the card says "Loading the subscriptions…", a failed read its reason
// with "Reload"; a user without a subscription sees the empty text of that page and the token use per hour alone, with
// its own switch of the range, as there. A platform admin also sees the chart "GitHub quota" below them, over the same
// period (`GitHubQuotaChart`, the owner's order of 2026-12-27). The hours are asked for beside the figures, and the chart's code
// beside both: nothing of the page waits for them, and a failed read of the hours is that chart's line only.
import '../../../core/i18n/lazy/home';
import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { dayClock } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import { workspaceOf } from '../../../core/subscriptions/overview-view';
import { DEFAULT_HISTORY_RANGE, historyRange } from '../../../core/subscriptions/summary';
import { CARD } from '../../calm/Card';
import { useChartCode } from '../../charts/Chart';
import { GitHubQuotaChart, useGitHubQuota } from '../../subscriptions/GitHubQuotaChart';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { NetFreeChart, TokenUseSection, useSubscriptionsRead } from '../../subscriptions/NetFree';
import { useTexts } from '../../subscriptions/texts';
import { useTokenUse } from '../../subscriptions/WorkspaceHoursChart';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';

/** A quiet link among the tools of a card's head (the prototype's "AI subscriptions"). */
const CARD_TOOL =
  'inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';

/** The reads of the card (the page makes them once: the start page of net free also follows a locked session) with the
 *  range and the preview of its charts. The figures, the hours and the code of the charts are asked for beside each other. */
export function useAvailabilityRead() {
  const [rangeId, onRange] = useState(DEFAULT_HISTORY_RANGE);
  const [foresee, onForesee] = useState(true);
  const state = useSubscriptionsRead(rangeId, false);
  const use = useTokenUse(historyRange(rangeId));
  // the hub answers the quota to platform admins alone: nobody else asks for it
  const quota = useGitHubQuota(usePlatformAdmin() === true, historyRange(rangeId).id);
  useChartCode();
  return { ...state, rangeId, onRange, foresee, onForesee, use, quota };
}

export function ModelAvailability({
  state,
  testId = 'home.availability',
}: {
  readonly state: ReturnType<typeof useAvailabilityRead>;
  readonly testId?: string;
}) {
  const { t, locale } = useTexts();
  const titleId = useId();
  const { page, now, rangeId, onRange, use } = state;
  // the page holds the figures of the summary, so both are there or neither (`useSubscriptionsRead`)
  const at = page === null ? null : state.read.summary!.at;
  const timeZone = localTimeZone();
  const workspace = page === null ? null : workspaceOf(page.variant);
  const headline = workspace?.headline ?? null;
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
          <>
            <p className="text-sm text-gray-700" data-testid={`${testId}.empty`}>
              {t('subscriptions.empty')}
            </p>
            <TokenUseSection rangeId={rangeId} onRange={onRange} use={use} testId={`${testId}.charts`} compact />
            <GitHubQuotaChart state={state.quota} />
          </>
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
            <NetFreeChart
              variant={page.variant}
              ready={state.read.range === rangeId}
              rangeId={rangeId}
              onRange={onRange}
              foresee={state.foresee}
              onForesee={state.onForesee}
              now={now}
              fable={false}
              label={t('subscriptions.charts')}
              testId={`${testId}.charts`}
              use={use}
              compact
              below={(axis) => <GitHubQuotaChart state={state.quota} axis={axis} />}
            />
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
