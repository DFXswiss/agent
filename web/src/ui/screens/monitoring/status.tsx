// The status of a VM and a work VM (CPU-HEALTH, DEVICE-LOAD, 08-monitoring.md section 6): the hub's `status` -
// memory and CPU, each "enough reserve", "tight" or "at the limit" from the VM's newest fresh measured sample - as
// badges, on the VM's row of the monitoring tree next to its memory alerts and on its row of the device load. A level
// the hub could not give (no fresh measured sample) is "unavailable" where a badge is asked for it, and left out of
// the row of the tree; an older hub gives none (no badge). A row of the tree whose sample turned stale since the hub
// judged it shows no badge either (the level was a state of then, not of now).
import type { StatusLevel, VmStatus } from '../../../core/monitoring/overview';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/deviceload';

const COLORS: Readonly<Record<StatusLevel | 'none', string>> = {
  ok: 'bg-green-100 text-green-900',
  tight: 'bg-amber-100 text-amber-900',
  at_limit: 'bg-red-100 text-red-900',
  none: 'bg-gray-100 text-gray-700',
};

/**
 * One badge of a resource level: "RAM: tight", "CPU: at the limit", or "unavailable" without a level. (The task lists'
 * `StatusBadge`, `screens/tasks/tickets.tsx`, shows the state of a captured task: another value, another list.)
 */
export function LevelBadge(props: {
  readonly of: 'memory' | 'cpu';
  readonly level: StatusLevel | null;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const level = props.level === null ? t('deviceload.unavailable') : t(`deviceload.status.${props.level}`);
  return (
    <span
      className={`rounded px-2 text-sm ${COLORS[props.level ?? 'none']}`}
      data-testid={props.testId}
      data-level={props.level ?? 'none'}
    >
      {t(`deviceload.status.${props.of}`, { level })}
    </span>
  );
}

/**
 * The badges of a row of the monitoring tree: the levels the hub gave (nothing from an older hub). While the row shows
 * memory alerts, their badge already says that the memory is at the limit, and why (the hub's memory `at_limit` comes
 * from the alerts): the memory level is left out, so the fact stands once.
 */
export function VmStatusBadges(props: {
  readonly status: VmStatus | null;
  readonly alerted: boolean;
  readonly prefix: string;
}) {
  const { status } = props;
  if (status === null) return null;
  return (
    <>
      {status.memory !== null && !props.alerted && (
        <LevelBadge of="memory" level={status.memory} testId={`${props.prefix}.status.memory`} />
      )}
      {status.cpu !== null && <LevelBadge of="cpu" level={status.cpu} testId={`${props.prefix}.status.cpu`} />}
    </>
  );
}
