// "Switch now" of an outdated VM (ADR-093, 06-web.md section 7.2), asked for from the row of its workgroup and from the
// list page of the workgroup's outdated VMs.
import '../../../core/i18n/lazy/workgroups';
import { useEffect } from 'react';
import type { OutdatedVm } from '../../../core/tasks/vmswitch';
import { Info, InfoField } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { ActionDialog } from '../members/ActionDialog';
import { MovingSessions, WithoutStateList } from './vmholds';

/** The confirmation of "Switch now" with its preview: which paused sessions move along. */
export function VmSwitchDialog({
  org,
  wg,
  vm,
  run,
  onDone,
  onClose,
}: {
  readonly org: string;
  readonly wg: string;
  readonly vm: OutdatedVm;
  readonly run: () => Promise<void>;
  readonly onDone: () => void;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  // a confirmation has no field: its first button, "Cancel", takes the focus, not the (i) that stands before it (this
  // effect runs after the dialog's own)
  useEffect(
    () => document.querySelector<HTMLElement>('[data-testid="workgroups.vm-switch.dialog.cancel"]')!.focus(),
    [],
  );
  const title = t('workgroups.vm-switch.title', { vm: vm.vm_id });
  return (
    <ActionDialog
      title={title}
      testId="workgroups.vm-switch.dialog"
      confirmLabel={t('workgroups.vm-switch.confirm')}
      run={run}
      onDone={onDone}
      onClose={onClose}
    >
      <InfoField
        info={
          <Info topic={title} testId="workgroups.vm-switch.dialog.info">
            {t('workgroups.vm-switch.how')}
          </Info>
        }
      >
        <p>{t('workgroups.vm-switch.body')}</p>
      </InfoField>
      <MovingSessions org={org} wg={wg} vm={vm} />
      <WithoutStateList org={org} wg={wg} vm={vm} />
    </ActionDialog>
  );
}
