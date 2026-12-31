// The checks of a task that wait for a device in the hub's own queue, above the runs of the tab "CI" (06-web.md section
// 5.6a, contracts/changes/CI-WAITS.md): per run, time and reason the names and cores of the checks, since when they wait,
// why, and each device of the workgroup by its name with what it lacks. The tab of all runs shows the first ten checks of the
// queue, the address of one run the first ten of its own; with more, "Show all" leads to the list page of them
// (`ui/screens/task/CiScreen.tsx`), which keeps the run. It has no number, because the hub stores none (E-101).
//
// The list is read when the view opens, whenever the live frame `ci_waits` names the task and after every reconnect. A
// failed read keeps what was read before; the view shows the failure with its "Try again".
import { useCallback } from 'react';
import '../../../core/i18n/lazy/ci';
import { byReason, type CiWait, readCiWaits, type WaitGroup, waitGroups, waitKey } from '../../../core/ci/waits';
import { parseTime } from '../../../core/encoding/time';
import { Card } from '../../calm/Card';
import { Overview, OverviewList } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useDeviceNames } from '../../screens/devices/labels';
import { type PagedList, usePagedList } from '../../screens/members/usePagedList';
import { useAppEnv } from '../../shell/context';
import { EventTime } from '../chat/EventTime';

/** The checks of `taskId` that wait for a device, those of `run` alone where it names one, ten a page in the order of
 *  the queue; read only once `ready`. */
export function useCiWaits(taskId: string, run: string | null, ready: boolean): PagedList<CiWait> {
  const { app } = useAppEnv();
  const changes = useStore((state) => state.ciWaits.changes[taskId] ?? 0, app.store);
  const read = useCallback((before: string | null) => readCiWaits(app.tasks, taskId, run, before), [app, taskId, run]);
  const list = usePagedList(read, waitKey, changes, ready);
  useLiveReload(app.store, list.reload);
  return list;
}

/** Checks of one run that wait since the same time for the same reason, as one row shows them. */
export interface WaitItem {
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

export function WaitRow({ item }: RowProps<WaitItem>) {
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

const groupKey = ({ group }: WaitItem): string => group.id;

/** The card of the waiting checks; nothing while none waits. `allTo`: the list page of them. */
export function Waits({
  waits,
  run,
  org,
  allTo,
}: {
  readonly waits: PagedList<CiWait>;
  readonly run: string | null;
  readonly org: string;
  readonly allTo: string;
}) {
  const { t } = useI18n();
  if (waits.rows === null || waits.rows.length === 0) return null;
  const items = waitGroups(waits.rows).map((group): WaitItem => ({ group, org }));
  return (
    <Overview more={waits.more} allTo={allTo} filters={{ run }} testId="ci.waits.overview">
      <Card title={t('ci.waits.title')} titleId="ci-waits" testId="ci.waits">
        <OverviewList
          items={items}
          getKey={groupKey}
          Row={WaitRow}
          label={t('ci.waits.title')}
          framed={false}
          testId="ci.waits.list"
        />
      </Card>
    </Overview>
  );
}
