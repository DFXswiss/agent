// The token use per hour of a whole workspace on "My subscriptions" and on the start page (ADR-896 section 8, WS-HOURS,
// `core/subscriptions/workspace-hours.ts`): while the hub has the feature `workspace_usage` on and an organization is
// active, the bar chart "Token use per hour" counts every session of that organization on any access, not only the
// subscriptions the page lists (`TokenUseChart` chooses; off, `HoursChart` as before). Above the bars the hub's total of
// the range and the people who used most, each with their tokens, and the way to "Who used how much"; the bars split
// per person (the default: one colour per person, named from the organization's member list, oneself as "you") or per
// access kind (a switch), at most four parts a bar – one per colour of the theme: beyond four lines the first three and
// the hub's sum of the others ("n further people", `workspaceParts`); the tooltip and the data table name each part and the hub's total of the hour. Read when
// shown (or with the page that shows it, `useTokenUse`), when the range or the organization changes and every `REFRESH_MS`; loading, failure with reload and the empty
// state as the chart of the subscriptions shows them. The browser sums nothing.
import '../../core/i18n/lazy/monitoring';
import { type ComponentProps, useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatCompact, formatNumber, localTimeZone } from '../../core/i18n';
import { requestErrorCode } from '../../core/requests/client';
import { HISTORY_RANGES, type HistoryRange } from '../../core/subscriptions/summary';
import { HOUR_MS, hourLabel, hourTime } from '../../core/subscriptions/hours';
import { refreshed } from '../../core/subscriptions/orders';
import { formatTokens } from '../../core/subscriptions/usage';
import {
  loadWorkspaceHours,
  SPLITS,
  workspaceChart,
  type WorkspaceHours,
  workspaceParts,
  type WorkspaceSplit,
} from '../../core/subscriptions/workspace-hours';
import { selectDirectory } from '../../core/tasks/directory';
import { workspaceUsageOn } from '../../core/work/features';
import { Chart } from '../charts/Chart';
import { RangeSwitch } from '../charts/RangeSwitch';
import type { ChartAxis } from '../charts/types';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { personName } from '../names/names';
import { ToggleGroup } from '../responsive/ToggleGroup';
import { useUnits } from '../screens/monitoring/units';
import { useAppEnv } from '../shell/context';
import { ChartInfo } from './FreeChart';
import { HoursChart, HoursUnprepared, useHours } from './HoursChart';
import { useTexts } from './texts';
import { REFRESH_MS } from './useSubscriptions';

/** The most people named above the bars (a calm page, ADR-796): every other one is on "Who used how much". */
export const PEOPLE_SHOWN = 5;
/** The page of every person of "Who used how much" (ADR-103, ADR-796). */
export const PEOPLE_PAGE = '/subscriptions/usage/people';

/** The hours of a range of an organization as read. */
interface Read {
  readonly key: string;
  readonly hours: WorkspaceHours;
}

/** The hours of `range` of the organization `org`, read at once and every `REFRESH_MS` (`refreshed`; `org` null: nothing is read -
 *  the chart shows the hours its page read, `WorkspaceHoursChart`'s `hours`). */
export function useWorkspaceHours(org: string | null, range: HistoryRange) {
  const { app } = useAppEnv();
  const [found, setFound] = useState<Read | null>(null);
  // the failure belongs to its organization and range as the hours do: another one never shows it
  const [failed, setFailed] = useState<{ readonly key: string; readonly code: string } | null>(null);
  const [round, setRound] = useState(0);
  const key = `${org ?? ''} ${range.id}`;
  useEffect(() => {
    if (org === null) return;
    return refreshed(
      (live) => loadWorkspaceHours(app.tasks, org, range, app.tasks.now(), live),
      REFRESH_MS,
      (hours) => {
        setFound({ key, hours });
        setFailed(null);
      },
      (failure) => setFailed({ key, code: requestErrorCode(failure) }),
    );
  }, [app, org, range, key, round]);
  const reload = useCallback(() => {
    setFailed(null);
    setRound((value) => value + 1);
  }, []);
  return {
    read: found !== null && found.key === key ? found.hours : null,
    error: failed !== null && failed.key === key ? failed.code : null,
    reload,
  };
}

export type WorkspaceHoursState = ReturnType<typeof useWorkspaceHours>;

/** The organization whose whole workspace the bar chart counts: the active one while the hub has `workspace_usage` on,
 *  else null (the chart of the subscriptions the page lists). */
function useWorkspaceOrg(): string | null {
  const { app } = useAppEnv();
  const org = useStore((state) => state.session.activeOrg, app.store);
  const on = useStore(workspaceUsageOn, app.store);
  return on && org !== null ? org : null;
}

/** The token use per hour a page reads with its list and figures (owner rule 2026-12-12, whose bound was 100 ms
 *  then) for `TokenUseChart`: the workspace's hours while it counts the workspace, else the hours of the listed subscriptions -
 *  never both. */
export function useTokenUse(range: HistoryRange) {
  const org = useWorkspaceOrg();
  const hours = useHours(range, org === null);
  const workspace = useWorkspaceHours(org, range);
  return { hours, workspace };
}

export type TokenUse = ReturnType<typeof useTokenUse>;

/** The figures above the bars: the hub's total of the range and the people who used most, each with their tokens. */
function Figures({ hours, name }: { readonly hours: WorkspaceHours; readonly name: (id: string) => string }) {
  const { t, locale } = useTexts();
  const shown = hours.people.slice(0, PEOPLE_SHOWN);
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm" data-testid="subscriptions.hours.figures">
      <p>
        <span className="text-gray-700">{t('subscriptions.hours.workspace.total')}</span>{' '}
        <span className="font-semibold tabular-nums" data-testid="subscriptions.hours.total">
          {formatTokens(hours.total, locale)}
        </span>
      </p>
      {shown.length > 0 && (
        <ul className="flex min-w-0 flex-wrap gap-x-4" aria-label={t('subscriptions.hours.workspace.people')}>
          {shown.map((line) => (
            <li key={line.key} data-testid="subscriptions.hours.person" data-user={line.key}>
              {name(line.key)}: <span className="tabular-nums">{formatTokens(line.total, locale)}</span>
            </li>
          ))}
        </ul>
      )}
      <Link
        className="inline-flex min-h-11 items-center self-start text-blue-800 underline"
        to={PEOPLE_PAGE}
        data-testid="subscriptions.hours.people-link"
      >
        {/* no count: that page counts subscriptions only, so its people are not these (ADR-896 section 8d) */}
        {t('subscriptions.hours.workspace.people')}
      </Link>
    </div>
  );
}

/** The chart of the workspace `org` (module comment); `onRange`, `axis`, `hours` and `compact` as `HoursChart` takes them. */
export function WorkspaceHoursChart({
  org,
  range,
  onRange,
  axis,
  hours,
  compact = false,
}: {
  readonly org: string;
  readonly range: HistoryRange;
  readonly onRange?: ((id: string) => void) | undefined;
  readonly axis?: ChartAxis | undefined;
  /** The hours its page read already (`useTokenUse`); absent, the chart reads them itself. */
  readonly hours?: WorkspaceHoursState | undefined;
  readonly compact?: boolean | undefined;
}) {
  const { app } = useAppEnv();
  const { t } = useTexts();
  const { locale } = useI18n();
  const units = useUnits();
  const time = useMemo(() => hourTime(locale, localTimeZone()), [locale]);
  const [split, setSplit] = useState<WorkspaceSplit>('person');
  const own = useWorkspaceHours(hours === undefined ? org : null, range);
  const { read, error, reload } = hours ?? own;
  const me = useStore((state) => state.me.userId, app.store);
  const directory = useStore(selectDirectory(org), app.store);
  const name = useCallback(
    (id: string) => (id === me ? t('subscriptions.hours.you') : personName(t, directory, id)),
    [me, t, directory],
  );
  const data = useMemo(() => (read === null ? null : workspaceChart(read, split)), [read, split]);
  const title = t('subscriptions.hours.title');
  return (
    <section
      className="flex flex-col gap-2"
      data-testid="subscriptions.hours"
      data-range={range.id}
      data-scope="workspace"
    >
      {onRange !== undefined && (
        <span className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="text-sm text-gray-700" aria-hidden="true" data-testid="subscriptions.hours.range.label">
            {t('monitoring.range.label')}
          </span>
          <RangeSwitch ranges={HISTORY_RANGES} value={range} onChange={onRange} testId="subscriptions.hours.range" />
        </span>
      )}
      {error !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="subscriptions.hours.failed" data-code={error}>
          {t('monitoring.chart.failed', { title, code: error })}{' '}
          <button
            type="button"
            className="min-h-11 underline"
            onClick={reload}
            data-testid="subscriptions.hours.reload"
          >
            {t('subscriptions.reload')}
          </button>
        </p>
      )}
      {read !== null && !read.prepared && <HoursUnprepared />}
      {read === null || data === null ? (
        error === null && (
          <p className="text-sm text-gray-600" data-testid="subscriptions.hours.loading">
            {t('monitoring.chart.loading')}
          </p>
        )
      ) : (
        <>
          <Figures hours={read} name={name} />
          <ToggleGroup
            value={split}
            values={SPLITS}
            label={t('subscriptions.hours.split.label')}
            text={(value) => t(`subscriptions.hours.split.${value}`)}
            onChange={setSplit}
            testId="subscriptions.hours.split"
          />
          <Chart
            id="subscriptions-hours"
            title={title}
            quietTable={compact}
            info={
              <ChartInfo
                title={title}
                text={t('subscriptions.hours.workspace.note')}
                testId="subscriptions.hours.note"
              />
            }
            data={data}
            labels={workspaceParts(read, split).map((part) =>
              part.count !== null
                ? t(`subscriptions.hours.rest.${split}`, { count: formatNumber(part.count, locale) })
                : split === 'person'
                  ? name(part.key)
                  : t(`subscriptions.hours.access.${part.key}`),
            )}
            totals={{ label: t('subscriptions.hours.total'), values: read.hours.map((hour) => hour.tokens) }}
            format={units.number}
            formatTime={(seconds) => hourLabel(seconds * 1000, time)}
            formatTick={units.tick}
            bars={HOUR_MS / 1000}
            formatAxis={(value) => formatCompact(value, locale)}
            axis={axis}
          />
        </>
      )}
    </section>
  );
}

/** The bar chart "Token use per hour" of "My subscriptions" and of the start page: the whole workspace of the active organization while the
 *  hub has `workspace_usage` on (`WorkspaceHoursChart`), else the subscriptions the page lists (`HoursChart`).
 *  `hours` and `workspace`: what its page read (`useTokenUse`); absent, the chart reads itself. */
export function TokenUseChart({
  workspace,
  ...props
}: ComponentProps<typeof HoursChart> & { readonly workspace?: WorkspaceHoursState | undefined }) {
  const org = useWorkspaceOrg();
  if (org !== null) {
    return (
      <WorkspaceHoursChart
        org={org}
        range={props.range}
        onRange={props.onRange}
        axis={props.axis}
        hours={workspace}
        compact={props.compact}
      />
    );
  }
  return <HoursChart {...props} />;
}
