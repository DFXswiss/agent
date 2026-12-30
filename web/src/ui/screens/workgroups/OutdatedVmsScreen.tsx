// The outdated VMs of a workgroup, the list page `/o/:org/workgroups/:wg/vms` below the page "Workgroups" (06-web.md
// section 7.2, ADR-093): a row per hold of each VM (one row for a VM nothing holds), per paused session that moves along
// and per session that continues without the state of the old VM. `?vm=` and `?kind=` choose one VM and one of these
// kinds, as the row of the workgroup and the confirmation of "Switch now" link them. The hub serves the switch status
// with the devices of the workgroup, whole; the VMs stand in its order or the longest held first, each with its rows
// together. The first row of each VM that the filters and the search leave offers "Switch
// now" (`VmSwitchDialog.tsx`) unless the VM switches already, as the row of the workgroup does for the first ten VMs; the
// hub refuses members without administration rights.
import '../../../core/i18n/lazy/workgroups';
import { useEffect, useMemo, useState } from 'react';
import { useLocation, useParams } from 'react-router-dom';
import { SEARCH_KEY, searchMatches, SORT_KEY } from '../../../core/calm/query';
import { requestErrorCode } from '../../../core/requests/client';
import { loadWorkgroupDevices } from '../../../core/tasks/placement';
import {
  type OutdatedVm,
  outdatedVms,
  requestVmSwitch,
  shortId,
  type VmUpgradeHold,
  type WithoutState,
} from '../../../core/tasks/vmswitch';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { asGiven } from '../../calm/orders';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { RowMenu } from '../../calm/RowMenu';
import { useQueryParam } from '../../calm/useQuery';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { KIND_KEY, VM_KEY, VM_KINDS, type VmKind, workgroupsPath } from './paths';
import { VmSwitchDialog } from './VmSwitchDialog';
import { HoldLine, VmLine, WithoutLine } from './vmholds';

type Listed = { readonly vm: OutdatedVm; readonly key: string } & (
  | { readonly kind: 'held'; readonly hold: VmUpgradeHold | null }
  | { readonly kind: 'moves'; readonly session: string }
  | { readonly kind: 'without'; readonly item: WithoutState }
);

/** `onSwitch`: "Switch now" of the VM, on the first of its rows the page shows, unless it switches already. */
type Entry = Listed & { readonly onSwitch: ((vm: OutdatedVm) => void) | null };

/** What the search matches: the VM and the session of the row. */
const textOf = (row: Listed): string =>
  [
    row.vm.vm_id,
    row.kind === 'held' ? (row.hold?.session_id ?? '') : '',
    row.kind === 'moves' ? row.session : '',
    row.kind === 'without' ? row.item.session_id : '',
  ].join(' ');

/** The rows of the VMs in the order of the hub; `shows`: whether the page shows a row with its filter and its search,
 *  the first such row of a VM offers "Switch now". */
function entriesOf(
  vms: readonly OutdatedVm[],
  shows: (row: Listed) => boolean,
  choose: (vm: OutdatedVm) => void,
): readonly Entry[] {
  return vms.flatMap((vm): Entry[] => {
    const { holds, sessions, without_state: without } = vm.upgrade;
    const key = (of: VmKind, id: string) => `${vm.device_id}.${vm.vm_id}.${of}.${id}`;
    const listed = [
      ...(holds.length === 0 ? [null] : holds).map((hold): Listed => ({
        vm,
        kind: 'held',
        hold,
        key: key('held', hold === null ? '' : `${hold.reason}.${hold.session_id ?? ''}`),
      })),
      ...sessions.map((session): Listed => ({
        vm,
        kind: 'moves',
        session,
        key: key('moves', session),
      })),
      ...without.map((item): Listed => ({
        vm,
        kind: 'without',
        item,
        key: key('without', item.session_id),
      })),
    ];
    const first = vm.upgrade.status === 'switching' ? -1 : listed.findIndex(shows);
    return listed.map((row, index): Entry => ({ ...row, onSwitch: index === first ? choose : null }));
  });
}

/** The order by the time the hub names a VM as held since. */
const SINCE = 'since';
/** The hub's time since when a VM is held, the longest of its holds; one nothing holds comes after every other. */
const heldSince = ({ upgrade }: OutdatedVm): number =>
  Math.min(...upgrade.holds.map((hold) => Date.parse(hold.since)), Number.MAX_SAFE_INTEGER);

const READ = { failed: 'workgroups.vms.failed', loading: 'workgroups.vms.loading', testId: 'workgroups.vms' } as const;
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
  const { vm, onSwitch } = entry;
  const line = (
    <div className="flex min-w-0 flex-1 flex-col gap-1 text-sm [overflow-wrap:anywhere]">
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
  if (onSwitch === null) return line;
  return (
    <div className="flex min-w-0 items-start gap-2">
      {line}
      <RowMenu
        name={vm.vm_id}
        items={[
          {
            id: `vm-switch-${vm.vm_id}`,
            label: t('workgroups.vm-switch.item', { vm: vm.vm_id }),
            onSelect: () => onSwitch(vm),
            testId: 'workgroups.vm-switch.open',
          },
        ]}
        testId="workgroups.vms.menu"
      />
    </div>
  );
}

export function OutdatedVmsScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const [read, setRead] = useState<{
    readonly wg: string;
    readonly vms: readonly OutdatedVm[] | null;
    readonly code: string | null;
  } | null>(null);
  // the confirmation belongs to the address it was opened at: a link in it leads to this page with other filters
  const { key: address } = useLocation();
  const [chosen, setChosen] = useState<{ readonly vm: OutdatedVm; readonly address: string } | null>(null);
  // changes after a switch was asked for: the VMs are read again
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let current = true;
    loadWorkgroupDevices(app.tasks, wg).then(
      (found) => current && setRead({ wg, vms: outdatedVms(found.devices), code: null }),
      // a failed re-read keeps the VMs shown so far and says so above them
      (failure: unknown) =>
        current &&
        setRead((before) => ({
          wg,
          vms: before?.wg === wg ? before.vms : null,
          code: requestErrorCode(failure),
        })),
    );
    return () => {
      current = false;
    };
  }, [app, wg, version]);
  const found = read?.wg === wg ? read : null;
  const vms = found?.vms ?? null;
  const [kind] = useQueryParam(KIND_KEY);
  const [query] = useQueryParam(SEARCH_KEY);
  const [sort] = useQueryParam(SORT_KEY);
  const items = useMemo(() => {
    const shows = (row: Listed) => (kind === '' || row.kind === kind) && searchMatches(textOf(row), query, locale);
    const all = vms ?? [];
    const ordered = sort === SINCE ? [...all].sort((a, b) => heldSince(a) - heldSince(b)) : all;
    return entriesOf(ordered, shows, (vm) => setChosen({ vm, address }));
  }, [vms, kind, query, locale, address, sort]);
  // the VMs are ordered, not the rows: the rows of a VM stay together, and the first one shown offers its switch
  const sorts = useMemo(
    (): readonly SortDef<Entry>[] => [
      { id: 'given', label: t('calm.list.sort.given'), compare: asGiven },
      { id: SINCE, label: t('workgroups.vms.sort.since'), compare: asGiven },
    ],
    [t],
  );
  const view = { answer: vms, error: found?.code ?? null, reload: () => setVersion((n) => n + 1) };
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
    <>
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
        text={textOf}
        sorts={sorts}
        ready={vms !== null}
        intro={<StaleFailure read={view} {...READ} />}
        empty={
          vms === null ? (
            <ReadState read={view} {...READ} />
          ) : (
            <p className="text-gray-600" data-testid="workgroups.vms.empty">
              {t('workgroups.vms.empty')}
            </p>
          )
        }
        testId="workgroups.vms"
      />
      {chosen !== null && chosen.address === address && (
        <VmSwitchDialog
          org={org}
          wg={wg}
          vm={chosen.vm}
          run={async () => {
            await requestVmSwitch(app.tasks, wg, chosen.vm.vm_id);
          }}
          onDone={() => {
            setChosen(null);
            setVersion((n) => n + 1);
          }}
          onClose={() => setChosen(null)}
        />
      )}
    </>
  );
}
