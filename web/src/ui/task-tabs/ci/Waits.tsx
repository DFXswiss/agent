// The checks of a task that wait for a device in the hub's own queue, above the runs of the tab "CI" (06-web.md section
// 5.6a, contracts/changes/CI-WAITS.md): per run and reason the names and cores of the checks, since when they wait, why,
// and each device of the workgroup by its name with what it lacks. The tab of all runs shows the first ten entries, the
// address of one run its own; both say how many of the task's waiting checks they show when that is not every one.
//
// The list is read when the tab opens, whenever the live frame `ci_waits` names the task and after every reconnect. A
// failed read keeps what was read before; the tab shows the failure with its "Try again".
import { useCallback, useEffect, useState } from 'react';
import '../../../core/i18n/lazy/ci';
import { byReason, type CiWaits, readCiWaits, type WaitGroup, waitGroups } from '../../../core/ci/waits';
import { parseTime } from '../../../core/encoding/time';
import { requestErrorCode } from '../../../core/requests/client';
import { Card } from '../../calm/Card';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useDeviceNames } from '../../screens/devices/labels';
import { useAppEnv } from '../../shell/context';
import { EventTime } from '../chat/EventTime';

interface Read {
  readonly task: string;
  readonly waits: CiWaits | null;
  readonly code: string | null;
}

/** The checks of `taskId` that wait for a device, null until they were read once; read only once `ready`. */
export function useCiWaits(taskId: string, ready: boolean) {
  const { app } = useAppEnv();
  const changes = useStore((state) => state.ciWaits.changes[taskId] ?? 0, app.store);
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, again);
  const [read, setRead] = useState<Read | null>(null);
  useEffect(() => {
    if (!ready) return undefined;
    let newest = true;
    readCiWaits(app.tasks, taskId).then(
      (waits) => newest && setRead({ task: taskId, waits, code: null }),
      (failure: unknown) =>
        newest &&
        setRead((before) => ({
          task: taskId,
          waits: before?.task === taskId ? before.waits : null,
          code: requestErrorCode(failure),
        })),
    );
    return () => {
      newest = false;
    };
  }, [app, taskId, ready, changes, round]);
  const shown = read?.task === taskId ? read : null;
  return { waits: shown?.waits ?? null, code: shown?.code ?? null, loading: shown === null, again };
}

interface WaitItem {
  readonly group: WaitGroup;
  readonly org: string;
}

function Devices({ group: { first }, org }: WaitItem) {
  const { t } = useI18n();
  const name = useDeviceNames([org]);
  return (
    <>
      {byReason(first.devices).map(([reason, ids]) => (
        <p key={reason} className="text-sm text-gray-600" data-testid="ci.wait.devices" data-reason={reason}>
          {t('ci.waits.devices', {
            reason: t(`ci.waits.reason.${reason}`),
            names: ids.map((id) => name(id)).join(', '),
          })}
        </p>
      ))}
    </>
  );
}

function WaitRow({ item }: RowProps<WaitItem>) {
  const { t } = useI18n();
  const { first, checks } = item.group;
  return (
    <div
      className="flex min-w-0 flex-col gap-1"
      data-testid="ci.wait"
      data-run={first.run}
      data-why={first.why ?? 'none'}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
        <span className="min-w-0 font-semibold text-gray-900 [overflow-wrap:anywhere]" data-testid="ci.wait.head">
          {t('ci.run.head', { repo: first.repo, number: first.number, sha: first.head_sha.slice(0, 12) })}
        </span>
        <span className="text-xs text-gray-500">{t('ci.waits.asked')}</span>
        <EventTime at={parseTime(first.asked_at)} />
      </div>
      <p className="font-mono text-xs text-gray-900 [overflow-wrap:anywhere]" data-testid="ci.wait.checks">
        {checks.map(({ check, cpus }) => t('ci.waits.check', { check, cpus })).join(', ')}
      </p>
      <p className="text-sm text-gray-900" data-testid="ci.wait.why">
        {t(`ci.waits.why.${first.why ?? 'none'}`)} {first.since !== null && <EventTime at={parseTime(first.since)} />}
      </p>
      <Devices {...item} />
    </div>
  );
}

const waitKey = ({ group }: WaitItem): string => group.id;

/** The groups a view shows: those of `run`, or of every run of the task. */
export const shownGroups = (waits: CiWaits | null, run: string | null): readonly WaitGroup[] =>
  waitGroups((waits?.waiting ?? []).filter((wait) => run === null || wait.run === run));

/** The card of the waiting checks; nothing while none waits. */
export function Waits({
  waits,
  run,
  org,
}: {
  readonly waits: CiWaits | null;
  readonly run: string | null;
  readonly org: string;
}) {
  const { t } = useI18n();
  const groups = shownGroups(waits, run);
  if (waits === null || groups.length === 0) return null;
  const items = groups.slice(0, OVERVIEW_LIMIT).map((group): WaitItem => ({ group, org }));
  const shown = items.reduce((sum, { group }) => sum + group.checks.length, 0);
  // of one run the others are left out on purpose: only a list the hub or this card cut says so
  const cut = groups.length > items.length || waits.total > waits.waiting.length;
  return (
    <Card title={t('ci.waits.title')} titleId="ci-waits" testId="ci.waits">
      <OverviewList
        items={items}
        getKey={waitKey}
        Row={WaitRow}
        label={t('ci.waits.title')}
        framed={false}
        testId="ci.waits.list"
      />
      {cut && (
        <p className="px-4 pb-4 text-sm text-gray-600" data-testid="ci.waits.cut">
          {t('ci.waits.cut', { shown, total: waits.total })}
        </p>
      )}
    </Card>
  );
}
