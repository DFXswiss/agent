// What the device capacity charts of the monitoring page (`CapacityCharts`) and the full list of the runner usage
// (`RunnerUsageScreen`) share (08-monitoring.md section 6.3, feature `device_capacity_charts`): the read of a hub
// answer for the organization and range (`useHubRead`: now, again every `POLL_MS` and on "Reload"; an answer of
// another range or a page that was left is dropped, nothing is kept beyond the page), the range in the address, the
// state of a read, the names of the people and the row of one person.
//
// Every figure is the hub's (rule E-58): the page only formats it - percent, core hours (the hub's core-seconds over
// the seconds of an hour), cores, counts.
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import { capacityRange, DEFAULT_CAPACITY_RANGE, type RunnerPerson } from '../../../core/monitoring/capacity';
import type { Range } from '../../../core/monitoring/series';
import { formatCores } from '../../../core/monitoring/units';
import { requestErrorCode, type RequestsContext } from '../../../core/requests/client';
import { useQueryParam } from '../../calm/useQuery';
import { UsageBar } from '../../calm/UsageBar';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { POLL_MS } from './view';

/** The seconds of one hour: the unit core hours are shown in. */
const HOUR = 3600;

/** The address keys of the ranges of both charts (the full list keeps the one of the runner usage). */
export const CAPACITY_RANGE_KEY = 'capacity_range';
export const RUNNERS_RANGE_KEY = 'runners_range';

/** The range of a chart in the address under `key` (the default range leaves the address as it is). */
export function useRangeParam(key: string): readonly [Range, (id: string) => void] {
  const [value, setValue] = useQueryParam(key);
  const set = useCallback((id: string) => setValue(id === DEFAULT_CAPACITY_RANGE ? null : id), [setValue]);
  return [capacityRange(value), set] as const;
}

export interface HubRead<T> {
  /** The newest answer of this organization and range, null until it is read. */
  readonly value: T | null;
  /** The error code of the newest failed read, null while none failed. */
  readonly error: string | null;
  readonly reload: () => void;
}

/** The hub's answer of `load` for `org` and `range` (module comment). */
export function useHubRead<T>(
  load: (context: RequestsContext, org: string, range: string) => Promise<T>,
  org: string,
  range: string,
): HubRead<T> {
  const { app } = useAppEnv();
  const [answer, setAnswer] = useState<{ readonly key: string; readonly value: T } | null>(null);
  const [failure, setFailure] = useState<{ readonly key: string; readonly code: string } | null>(null);
  const [round, setRound] = useState(0);
  const key = `${org} ${range}`;
  useEffect(() => {
    let live = true;
    const read = () =>
      load(app.tasks, org, range).then(
        (value) => {
          if (!live) return;
          setAnswer({ key, value });
          setFailure(null);
        },
        (error: unknown) => {
          if (live) setFailure({ key, code: requestErrorCode(error) });
        },
      );
    void read();
    const timer = setInterval(() => void read(), POLL_MS);
    return () => {
      live = false;
      clearInterval(timer);
    };
  }, [app, load, org, range, key, round]);
  const reload = useCallback(() => {
    setFailure(null);
    setRound((value) => value + 1);
  }, []);
  return {
    value: answer?.key === key ? answer.value : null,
    error: failure?.key === key ? failure.code : null,
    reload,
  };
}

/** The state of a read while it has no answer: "loading", or the failure with its reason and "Reload" (like the
 *  costs pages' `ReadState`: the reason from the shared helper, the error page's "Reload"). */
export function ReadState({
  read,
  failed,
  testId,
}: {
  readonly read: HubRead<unknown>;
  /** The catalog key of the failure's sentence (with `{reason}`). */
  readonly failed: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const reason = useReason();
  if (read.error !== null)
    return (
      <p role="alert" className="text-sm text-red-800" data-testid={`${testId}.error`} data-code={read.error}>
        {t(failed, { reason: reason(read.error) })}{' '}
        <button type="button" className="min-h-11 underline" onClick={read.reload} data-testid={`${testId}.reload`}>
          {t('app.error.reload')}
        </button>
      </p>
    );
  if (read.value === null)
    return (
      <p className="text-sm text-gray-600" role="status" data-testid={`${testId}.loading`}>
        {t('monitoring.chart.loading')}
      </p>
    );
  return null;
}

/** A failed re-read beside the answer the page still shows (like the costs pages' `StaleFailure`): its reason and
 *  "Reload" above the kept rows, so they never look current. Nothing without an answer: the page's empty state says
 *  the read then (`ReadState`). */
export function StaleFailure(props: Parameters<typeof ReadState>[0]) {
  if (props.read.value === null || props.read.error === null) return null;
  return <ReadState {...props} />;
}

/** Core-seconds as the page writes them: "12.5 core hours". */
export function useCoreHours(): (coreSeconds: number) => string {
  const { t, locale } = useI18n();
  return useCallback(
    (coreSeconds) => t('monitoring.runners.core-hours', { value: formatCores(coreSeconds / HOUR, locale) }),
    [t, locale],
  );
}

/** One person of the runner usage with its name and its place in the hub's order. */
export interface RunnerItem {
  readonly person: RunnerPerson;
  /** The place in the hub's order (0: who used most). */
  readonly order: number;
  readonly name: string;
}

/** The people of the answer in the hub's order, each named by the organization's member list ("you" for oneself, an
 *  agent as "Agent of …"). */
export function useRunnerItems(org: string, people: readonly RunnerPerson[] | null): readonly RunnerItem[] {
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return useMemo(
    () =>
      (people ?? []).map((person, order) => ({
        person,
        order,
        name: person.userId === userId ? t('monitoring.runners.you') : personName(t, directory, person.userId),
      })),
    [people, t, directory, userId],
  );
}

export const runnerKey = (item: RunnerItem): string => item.person.userId;
export const runnerText = (item: RunnerItem): string => item.name;
export const runnerAttributes = (item: RunnerItem) => ({
  'data-testid': 'monitoring.runners.row',
  'data-user': item.person.userId,
});

/** The row of one person: name, share of everybody's use as a bar, core hours and, quieter, sessions and work VMs. */
export function RunnerRow({ item }: RowProps<RunnerItem>) {
  const { t, locale } = useI18n();
  const coreHours = useCoreHours();
  const { person, name } = item;
  const count = (value: number) => formatNumber(value, locale);
  const secondary = [
    person.sessions === 1
      ? t('monitoring.runners.sessions.one')
      : t('monitoring.runners.sessions.many', { count: count(person.sessions) }),
    person.workvms === 1
      ? t('monitoring.runners.workvms.one')
      : t('monitoring.runners.workvms.many', { count: count(person.workvms) }),
  ].join(' · ');
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="monitoring.runners.person">
      <span
        className="min-w-0 basis-full font-medium [overflow-wrap:anywhere] md:shrink-0 md:basis-48 md:truncate"
        title={name}
        data-testid="monitoring.runners.name"
      >
        {name}
      </span>
      <span className="flex min-w-0 grow basis-40 items-center">
        <UsageBar
          share={person.share}
          label={t('monitoring.runners.bar', { name })}
          testId="monitoring.runners.share"
        />
      </span>
      <span className="shrink-0 font-semibold tabular-nums lg:w-48" data-testid="monitoring.runners.core-hours">
        {coreHours(person.coreSeconds)}
      </span>
      <span className="shrink-0 text-sm tabular-nums text-gray-600 lg:w-48" data-testid="monitoring.runners.secondary">
        {secondary}
      </span>
    </div>
  );
}
