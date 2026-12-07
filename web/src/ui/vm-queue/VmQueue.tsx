// The VM start queue of one device for platform admins (VM-QUEUE, 08-monitoring.md section 4.2): a table "Queue" with one row
// per kind that has waiting starts - kind, number waiting, enqueued from - to, longest wait - and per row its entries on
// a click (task, requested size, reason, waiting since). Without a report the queue reads "not available", never empty;
// an empty report reads "nobody waiting". The measurement time and its age are shown; ages count on the shared second
// clock of the monitoring, and the report is greyed once that clock is past the hub's `stale_at`.
import '../../core/i18n/lazy/vmqueue';
import { useState } from 'react';
import { formatClock, localTimeZone } from '../../core/i18n';
import { type DeviceQueue, type QueueEntry, type QueueGroup, queueGroups } from '../../core/platform/vm-queue';
import { useI18n } from '../i18n';
import { useSecond } from '../screens/monitoring/clock';
import { FreshnessNote, Toggle } from '../screens/monitoring/parts';
import { useUnits } from '../screens/monitoring/units';

const MIB = 1024 * 1024;

export interface VmQueueProps {
  /** The device's queue; null when its runner does not report one. */
  readonly queue: DeviceQueue | null;
  /** The title of a task where the reader knows it (decrypted), else undefined: the task ID is shown. */
  readonly taskTitle?: (taskId: string) => string | undefined;
  readonly testId: string;
}

export function VmQueue(props: VmQueueProps) {
  const { t } = useI18n();
  const now = useSecond();
  const heading = `${props.testId}-heading`;
  return (
    <section aria-labelledby={heading} className="flex flex-col gap-2" data-testid={props.testId}>
      <h3 id={heading} className="font-semibold">
        {t('vmqueue.heading')}
      </h3>
      {props.queue === null ? (
        <p className="text-sm text-gray-600" data-testid={`${props.testId}-unavailable`}>
          {t('vmqueue.unavailable')}
        </p>
      ) : (
        <Report queue={props.queue} now={now} taskTitle={props.taskTitle} testId={props.testId} />
      )}
    </section>
  );
}

function Report(props: {
  readonly queue: DeviceQueue;
  readonly now: number;
  readonly taskTitle: VmQueueProps['taskTitle'];
  readonly testId: string;
}) {
  const { t } = useI18n();
  const clock = useClock();
  const measured = Date.parse(props.queue.ts);
  const ageMs = Math.max(0, props.now - measured);
  const groups = queueGroups(props.queue, props.now);
  return (
    <>
      <p className="flex flex-wrap items-center gap-2 text-sm" data-testid={`${props.testId}-measured`}>
        <span>{t('vmqueue.measured', { time: clock(measured) })}</span>
        <FreshnessNote
          freshness={{ stale: props.queue.stale || props.now > Date.parse(props.queue.stale_at), ageMs }}
          testId={`${props.testId}-age`}
        />
      </p>
      {groups.length === 0 ? (
        <p className="text-sm text-gray-600" data-testid={`${props.testId}-empty`}>
          {t('vmqueue.empty')}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm" data-testid={`${props.testId}-table`}>
            <thead>
              <tr className="text-xs text-gray-600">
                <th scope="col" className="py-1 pr-3">
                  {t('vmqueue.col.kind')}
                </th>
                <th scope="col" className="py-1 pr-3">
                  {t('vmqueue.col.waiting')}
                </th>
                <th scope="col" className="py-1 pr-3">
                  {t('vmqueue.col.enqueued')}
                </th>
                <th scope="col" className="py-1">
                  {t('vmqueue.col.longest')}
                </th>
              </tr>
            </thead>
            {groups.map((group) => (
              <Group
                key={group.kind}
                group={group}
                now={props.now}
                taskTitle={props.taskTitle}
                testId={`${props.testId}-${group.kind}`}
              />
            ))}
          </table>
        </div>
      )}
    </>
  );
}

function Group(props: {
  readonly group: QueueGroup;
  readonly now: number;
  readonly taskTitle: VmQueueProps['taskTitle'];
  readonly testId: string;
}) {
  const { t } = useI18n();
  const units = useUnits();
  const clock = useClock();
  const [open, setOpen] = useState(false);
  const { group } = props;
  const panel = `${props.testId}-entries`;
  return (
    <tbody data-testid={props.testId}>
      <tr className="border-t border-gray-200">
        <td className="py-1 pr-3">
          <Toggle open={open} onToggle={() => setOpen(!open)} controls={panel} testId={`${props.testId}-toggle`}>
            {t(`vmqueue.kind.${group.kind}`)}
          </Toggle>
        </td>
        <td className="py-1 pr-3 tabular-nums" data-testid={`${props.testId}-waiting`}>
          {group.waiting}
        </td>
        <td className="py-1 pr-3 tabular-nums" data-testid={`${props.testId}-range`}>
          {group.from === null || group.to === null
            ? '–'
            : t('vmqueue.range', { from: clock(group.from), to: clock(group.to) })}
        </td>
        <td className="py-1 tabular-nums" data-testid={`${props.testId}-longest`}>
          {group.longestS === null ? '–' : units.duration(group.longestS)}
        </td>
      </tr>
      {open && (
        <tr id={panel}>
          <td colSpan={4} className="pb-2">
            <ul className="flex flex-col gap-1" data-testid={panel}>
              {group.entries.map((entry, index) => (
                <Entry
                  key={`${entry.since} ${entry.task_id ?? ''} ${String(index)}`}
                  entry={entry}
                  now={props.now}
                  taskTitle={props.taskTitle}
                  testId={`${props.testId}-entry`}
                />
              ))}
            </ul>
            {group.waiting > group.entries.length && (
              <p className="text-xs text-gray-600" data-testid={`${props.testId}-cut`}>
                {t('vmqueue.cut', { listed: group.entries.length, waiting: group.waiting })}
              </p>
            )}
          </td>
        </tr>
      )}
    </tbody>
  );
}

function Entry(props: {
  readonly entry: QueueEntry;
  readonly now: number;
  readonly taskTitle: VmQueueProps['taskTitle'];
  readonly testId: string;
}) {
  const { t } = useI18n();
  const units = useUnits();
  const clock = useClock();
  const { entry } = props;
  const since = Date.parse(entry.since);
  const memory = units.bytes(entry.memory_mib * MIB);
  const task =
    entry.task_id === null ? t('vmqueue.entry.task-none') : (props.taskTitle?.(entry.task_id) ?? entry.task_id);
  return (
    <li
      className="flex flex-col rounded border border-gray-200 px-2 py-1 sm:flex-row sm:gap-3"
      data-testid={props.testId}
    >
      <span className="font-medium break-all">{task}</span>
      <span className="tabular-nums">
        {entry.cpus === null
          ? t('vmqueue.entry.size-memory', { memory })
          : t('vmqueue.entry.size', { memory, cpus: entry.cpus })}
      </span>
      <span data-reason={entry.reason ?? 'none'}>{t(`vmqueue.reason.${entry.reason ?? 'none'}`)}</span>
      {entry.hold && <span data-testid={`${props.testId}-hold`}>{t('vmqueue.entry.hold')}</span>}
      <span className="text-gray-600">
        {t('vmqueue.entry.since', {
          time: clock(since),
          age: units.duration(Math.max(0, (props.now - since) / 1000)),
        })}
      </span>
    </li>
  );
}

/** A time of day in the user's zone (with the date when it is not today). */
function useClock(): (epochMs: number) => string {
  const { locale } = useI18n();
  const now = useSecond();
  return (epochMs) => formatClock(epochMs, { locale, timeZone: localTimeZone(), now });
}
