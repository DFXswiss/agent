// The outdated VMs of a workgroup, the list page `/o/:org/workgroups/:wg/vms` below the page "Workgroups" (06-web.md
// section 7.2, ADR-093): a row per hold of each VM (one row for a VM nothing holds), per paused session that moves along
// and per session that continues without the state of the old VM. `?vm=` and `?kind=` choose one VM and one of these
// kinds, as the row of the workgroup and the confirmation of "Switch now" link them. The hub serves the switch status
// with the devices of the workgroup, whole.
import '../../../core/i18n/lazy/workgroups';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { requestErrorCode } from '../../../core/requests/client';
import { loadWorkgroupDevices } from '../../../core/tasks/placement';
import {
  type OutdatedVm,
  outdatedVms,
  shortId,
  type VmUpgradeHold,
  type WithoutState,
} from '../../../core/tasks/vmswitch';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { KIND_KEY, VM_KEY, VM_KINDS, type VmKind, workgroupsPath } from './paths';
import { HoldLine, VmLine, WithoutLine } from './vmholds';

type Entry = { readonly vm: OutdatedVm; readonly key: string } & (
  | { readonly kind: 'held'; readonly hold: VmUpgradeHold | null }
  | { readonly kind: 'moves'; readonly session: string }
  | { readonly kind: 'without'; readonly item: WithoutState }
);

/** The rows of the VMs in the order of the hub. */
function entriesOf(vms: readonly OutdatedVm[]): readonly Entry[] {
  return vms.flatMap((vm): Entry[] => {
    const { holds, sessions, without_state: without } = vm.upgrade;
    const key = (kind: VmKind, id: string) => `${vm.device_id}.${vm.vm_id}.${kind}.${id}`;
    return [
      ...(holds.length === 0 ? [null] : holds).map((hold): Entry => ({
        vm,
        kind: 'held',
        hold,
        key: key('held', hold === null ? '' : `${hold.reason}.${hold.session_id ?? ''}`),
      })),
      ...sessions.map((session): Entry => ({ vm, kind: 'moves', session, key: key('moves', session) })),
      ...without.map((item): Entry => ({ vm, kind: 'without', item, key: key('without', item.session_id) })),
    ];
  });
}

const entryKey = (entry: Entry) => entry.key;
const attributesOf = (entry: Entry) => ({
  'data-testid': 'workgroups.vms.item',
  'data-vm': entry.vm.vm_id,
  'data-kind': entry.kind,
});
const matches = (entry: Entry, values: Readonly<Record<string, string>>): boolean =>
  (values[VM_KEY] === '' || values[VM_KEY] === entry.vm.vm_id) &&
  (values[KIND_KEY] === '' || values[KIND_KEY] === entry.kind);

function EntryRow({ item: entry }: RowProps<Entry>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm [overflow-wrap:anywhere]">
      {entry.kind === 'held' ? (
        <VmLine vm={entry.vm} />
      ) : (
        <span className="text-gray-600">{`${entry.vm.vm_id} · ${t(`workgroups.vms.kind.${entry.kind}`)}`}</span>
      )}
      {entry.kind === 'held' && entry.hold !== null && <HoldLine hold={entry.hold} />}
      {entry.kind === 'moves' && <span>{t('workgroups.vms.session', { session: shortId(entry.session) })}</span>}
      {entry.kind === 'without' && (
        <span className="text-amber-800">
          <WithoutLine item={entry.item} />
        </span>
      )}
    </div>
  );
}

export function OutdatedVmsScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const [read, setRead] = useState<{
    readonly wg: string;
    readonly vms: readonly OutdatedVm[] | null;
    readonly code: string | null;
  } | null>(null);
  useEffect(() => {
    let current = true;
    loadWorkgroupDevices(app.tasks, wg).then(
      (found) => current && setRead({ wg, vms: outdatedVms(found.devices), code: null }),
      (failure: unknown) => current && setRead({ wg, vms: null, code: requestErrorCode(failure) }),
    );
    return () => {
      current = false;
    };
  }, [app, wg]);
  const found = read?.wg === wg ? read : null;
  const vms = found?.vms ?? null;
  const items = useMemo(() => entriesOf(vms ?? []), [vms]);
  const text = useCallback(
    (entry: Entry) =>
      [
        entry.vm.vm_id,
        entry.kind === 'held' ? (entry.hold?.session_id ?? '') : '',
        entry.kind === 'moves' ? entry.session : '',
        entry.kind === 'without' ? entry.item.session_id : '',
      ].join(' '),
    [],
  );
  const filters = useMemo(
    (): readonly FilterDef[] => [
      {
        key: VM_KEY,
        label: t('workgroups.vms.filter.vm'),
        options: (vms ?? []).map((vm) => ({ value: vm.vm_id, label: vm.vm_id })),
      },
      {
        key: KIND_KEY,
        label: t('workgroups.vms.filter.kind'),
        options: VM_KINDS.map((kind) => ({ value: kind, label: t(`workgroups.vms.kind.${kind}`) })),
      },
    ],
    [t, vms],
  );
  return (
    <FullListPage<Entry>
      listId="workgroups.vms"
      title={t('workgroups.vms.title')}
      back={{ to: workgroupsPath(org), label: t('workgroups.title') }}
      filters={filters}
      matches={matches}
      items={items}
      getKey={entryKey}
      Row={EntryRow}
      rowAttributes={attributesOf}
      text={text}
      ready={vms !== null}
      empty={
        found !== null && found.code !== null ? (
          <p role="alert" className="text-red-800" data-testid="workgroups.vms.error" data-code={found.code}>
            {error(found.code).title}
          </p>
        ) : (
          <p className="text-gray-600" data-testid={vms === null ? 'workgroups.vms.loading' : 'workgroups.vms.empty'}>
            {t(vms === null ? 'workgroups.vms.loading' : 'workgroups.vms.empty')}
          </p>
        )
      }
      testId="workgroups.vms"
    />
  );
}
