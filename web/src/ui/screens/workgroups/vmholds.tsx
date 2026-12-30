// The outdated VMs of a workgroup as its row and the confirmation of "Switch now" show them (06-web.md section 7.2,
// ADR-093): at most ten VMs, ten holds of each and ten sessions, with one link to the list page of all of them
// (`OutdatedVmsScreen.tsx`), and the lines both share. The numbers are the hub's: a row reads the first ones alone.
import '../../../core/i18n/lazy/workgroups';
import type { WorkgroupDevices } from '../../../core/tasks/placement';
import {
  type OutdatedVm,
  outdatedVms,
  shortId,
  type VmUpgradeHold,
  type WithoutState,
} from '../../../core/tasks/vmswitch';
import { Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { TimeSentence } from '../../calm/TimeSentence';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { KIND_KEY, outdatedVmsPath, VM_KEY } from './paths';

/** One hold of a VM: who or what keeps it on the old version, since when. */
export function HoldLine({ hold }: { readonly hold: VmUpgradeHold }) {
  const { t } = useI18n();
  const now = useNow(false);
  return (
    <span className="text-amber-800" data-testid="workgroups.vm-switch.hold" data-reason={hold.reason}>
      <TimeSentence
        text={(time) =>
          t(`workgroups.vm-switch.hold.${hold.reason}`, {
            session: hold.session_id === null ? t('workgroups.vm-switch.session.none') : shortId(hold.session_id),
            time,
          })
        }
        at={Date.parse(hold.since)}
        variant="exact"
        now={now}
        testId="workgroups.vm-switch.hold.time"
      />
    </span>
  );
}

/** A session that continues without the state of the old VM: from which save, or fresh (HOT-24). */
export function WithoutLine({ item }: { readonly item: WithoutState }) {
  const { t } = useI18n();
  const now = useNow(false);
  const session = shortId(item.session_id);
  if (item.checkpoint_at === null) return <>{t('workgroups.vm-switch.without.fresh', { session })}</>;
  return (
    <TimeSentence
      text={(time) => t('workgroups.vm-switch.without.saved', { session, time })}
      at={Date.parse(item.checkpoint_at)}
      variant="exact"
      now={now}
      testId="workgroups.vm-switch.dialog.without.time"
    />
  );
}

/** Which VM has a new version, and whether it moves by itself or moves already. */
export function VmLine({ vm }: { readonly vm: OutdatedVm }) {
  const { t } = useI18n();
  const { status, golden_version: golden } = vm.upgrade;
  return (
    <>
      <span>{t('workgroups.vm-switch.line', { vm: vm.vm_id, golden })}</span>
      {status === 'moves' && <span>{t('workgroups.vm-switch.moves')}</span>}
      {status === 'switching' && <span>{t('workgroups.vm-switch.switching')}</span>}
    </>
  );
}

/** The outdated VMs of a workgroup and why each waits (ADR-093); "Switch now" of each is an item of the row menu. */
export function VmSwitchList(props: {
  readonly org: string;
  readonly wg: string;
  readonly devices: WorkgroupDevices;
  readonly requested: Readonly<Record<string, string>>;
}) {
  const { org, wg, devices, requested } = props;
  const { t } = useI18n();
  const now = useNow(false);
  const vms = outdatedVms(devices.devices);
  if (vms.length === 0) return null;
  return (
    <Overview
      total={devices.outdatedTotal}
      more={devices.outdatedMore}
      allTo={outdatedVmsPath(org, wg)}
      testId="workgroups.vm-switch.all"
    >
      <ul className="flex flex-col gap-2 text-sm" data-testid="workgroups.vm-switch">
        {vms.slice(0, OVERVIEW_LIMIT).map((vm) => {
          const { status, holds, holds_total: total } = vm.upgrade;
          const at = requested[vm.vm_id];
          return (
            <li
              key={vm.vm_id}
              className="flex flex-col gap-1"
              data-testid="workgroups.vm-switch.item"
              data-vm={vm.vm_id}
              data-status={status}
            >
              <VmLine vm={vm} />
              {status === 'held' && (
                <Overview
                  total={total}
                  more={holds.length > OVERVIEW_LIMIT}
                  allTo={outdatedVmsPath(org, wg, { [VM_KEY]: vm.vm_id, [KIND_KEY]: 'held' })}
                  testId="workgroups.vm-switch.holds"
                >
                  <span className="flex flex-col gap-1">
                    {holds.slice(0, OVERVIEW_LIMIT).map((hold) => (
                      <HoldLine key={`${hold.reason}.${hold.session_id ?? ''}`} hold={hold} />
                    ))}
                  </span>
                </Overview>
              )}
              {at !== undefined && (
                <span data-testid="workgroups.vm-switch.requested">
                  <TimeSentence
                    text={(time) => t('workgroups.vm-switch.requested', { time })}
                    at={Date.parse(at)}
                    variant="exact"
                    now={now}
                    testId="workgroups.vm-switch.requested.time"
                  />
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </Overview>
  );
}

/** In the confirmation of "Switch now": the paused sessions that move along, their number and the first ten. */
export function MovingSessions(props: { readonly org: string; readonly wg: string; readonly vm: OutdatedVm }) {
  const { org, wg, vm } = props;
  const { t } = useI18n();
  const { sessions, sessions_total: total } = vm.upgrade;
  const first = sessions.slice(0, OVERVIEW_LIMIT).map(shortId).join(', ');
  const ids = sessions.length > OVERVIEW_LIMIT || (total ?? 0) > OVERVIEW_LIMIT ? `${first}, …` : first;
  return (
    <Overview
      total={total}
      more={sessions.length > OVERVIEW_LIMIT}
      allTo={outdatedVmsPath(org, wg, { [VM_KEY]: vm.vm_id, [KIND_KEY]: 'moves' })}
      testId="workgroups.vm-switch.dialog.sessions.all"
    >
      <p data-testid="workgroups.vm-switch.dialog.sessions">
        {sessions.length === 0
          ? t('workgroups.vm-switch.sessions.none')
          : total === null
            ? t('workgroups.vm-switch.sessions.unnumbered', { ids })
            : t('workgroups.vm-switch.sessions', { count: total, ids })}
      </p>
    </Overview>
  );
}

/** In the confirmation of "Switch now": the sessions that continue without the state of the old VM (HOT-24). */
export function WithoutStateList(props: { readonly org: string; readonly wg: string; readonly vm: OutdatedVm }) {
  const { org, wg, vm } = props;
  const { t } = useI18n();
  const { without_state: items, without_state_total: total } = vm.upgrade;
  if (items.length === 0) return null;
  return (
    <div className="text-amber-800" data-testid="workgroups.vm-switch.dialog.without">
      <p>{t('workgroups.vm-switch.without')}</p>
      <Overview
        total={total}
        more={items.length > OVERVIEW_LIMIT}
        allTo={outdatedVmsPath(org, wg, { [VM_KEY]: vm.vm_id, [KIND_KEY]: 'without' })}
        testId="workgroups.vm-switch.dialog.without.all"
      >
        <ul className="list-disc pl-6">
          {items.slice(0, OVERVIEW_LIMIT).map((item) => (
            <li key={item.session_id} data-testid="workgroups.vm-switch.dialog.without.item">
              <WithoutLine item={item} />
            </li>
          ))}
        </ul>
      </Overview>
    </div>
  );
}
