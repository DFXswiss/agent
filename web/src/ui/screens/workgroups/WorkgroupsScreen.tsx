// Workgroups (06-web.md section 7.2, route `/o/:org/workgroups`, right org:member, edit: admin): names (decrypted
// `wg.profile`), my access, devices, archived flag. Admins create a workgroup (one batch: `wg_create`, grants for the
// chosen members, assignments of chosen devices, WK_1 for every reader, `wg.profile`), rename it and archive it (never
// the default workgroup), rename the organization (its default workgroup follows, `core/org/orgname.ts`) and set the
// unique name its addresses carry (`UniqueName.tsx`, ADR-2813). A workgroup has no default device (rules
// E-78 and E-79): its row shows "Automatic", and writers mark it a test workgroup (`PUT /v1/workgroups/{wg}/placement`
// with no device, 06-web.md section 7.3, ADR-112). Controls the user's verified rights
// do not allow are not rendered (section 1.2). The rows are the DFX Work design's card table with sortable heads and a
// row menu (rename, where tasks run, archive), windowed (ADR-086 section 1: at most `MAX_ROWS` rendered,
// `useRowWindow`), built once per log change; the members and devices of the create dialog are searchable pickers that
// render a bounded number of choices (`lists/Picker.tsx`). A VM of the workgroup that its device reports outdated
// shows why it waits (or that it moves when its sessions are paused) and offers "Switch now" with a preview of the
// paused sessions that move along (`POST /v1/workgroups/{wg}/vms/{vm}/switch`, ADR-093; the hub refuses members without
// administration rights). A device a platform operator retired (ADR-1006 C6, marked in the hub's device list) is in no
// device count of a row and no device choice of the create dialog; the default device and the composer read the
// workgroup's devices from the hub, which lists only active devices.
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { actionErrorCode } from '../../../core/org/batch';
import { setWorkgroupPlacement, type WorkgroupDevices } from '../../../core/tasks/placement';
import { type OutdatedVm, outdatedVms, requestVmSwitch, shortId } from '../../../core/tasks/vmswitch';
import { TimeSentence } from '../../calm/TimeSentence';
import { useNow } from '../../countdown/useNow';
import { useWorkgroupDevices } from '../../composer/DeviceChoice';
import { Dialog } from '../members/Dialog';
import { Link, useParams } from 'react-router-dom';
import { uuid7 } from '../../../core/encoding/ids';
import { submitBatch } from '../../../core/org/batch';
import { selectDeviceLabels } from '../../../core/org/devices';
import { type Access, canManage, memberRows } from '../../../core/org/members';
import {
  archivePlan,
  assignableDevices,
  createWorkgroupPlan,
  renameWorkgroup,
  workgroupName,
  type WorkgroupRow,
  workgroupRows,
} from '../../../core/org/workgroups';
import { renameOrg } from '../../../core/org/orgname';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { Card } from '../../calm/Card';
import { Info, InfoField, InfoRow } from '../../calm/Info';
import { type Column, ResponsiveTable, ROW_HIT } from '../../calm/ResponsiveTable';
import { RowMenu, type RowMenuItem } from '../../calm/RowMenu';
import { useTableSort } from '../../calm/useTableSort';
import { ActionDialog, BUTTON, PRIMARY } from '../members/ActionDialog';
import { useRowWindow } from '../members/lists';
import { memberName } from '../members/MembersScreen';
import { WindowMoves } from '../members/WindowMoves';
import { NoName } from '../../names/names';
import { useDeviceNames } from '../devices/labels';
import { useRetiredDevices } from '../devices/retired';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { SESSION_VM_CPUS_DEFAULT } from '../../../core/vmsize';
import { VmCpusSelect } from '../../vm/VmCpusSelect';
import { UniqueNameDialog } from './UniqueName';
import '../../../core/i18n/lazy/names';
import '../../../core/i18n/lazy/workgroups';
import { Page, PageHead } from '../../calm/Page';

export type Open =
  | { readonly kind: 'create' }
  | { readonly kind: 'org-rename' }
  | { readonly kind: 'unique-name'; readonly org: string }
  | { readonly kind: 'placement'; readonly row: WorkgroupRow }
  | { readonly kind: 'rename'; readonly row: WorkgroupRow }
  | { readonly kind: 'archive'; readonly row: WorkgroupRow }
  | { readonly kind: 'vm-switch'; readonly row: WorkgroupRow; readonly vm: OutdatedVm };

/** A member of the create dialog with the access chosen for it. */
interface MemberChoice {
  readonly id: string;
  readonly text: string;
  readonly access: string;
  /** The name with the access in words; null without an access. */
  readonly chosen: string | null;
  readonly choose: (user: string, value: string) => void;
}

/** A device of the create dialog and whether it is chosen. */
interface DeviceChoice {
  readonly id: string;
  readonly text: string;
  /** Whether the device has a label (else its ID is shown below the sentence). */
  readonly labelled: boolean;
  readonly checked: boolean;
  readonly toggle: (device: string, on: boolean) => void;
}

const choiceKey = (choice: { readonly id: string }) => choice.id;
const choiceText = (choice: { readonly text: string }) => choice.text;
const deviceChosen = (choice: DeviceChoice) => (choice.checked ? choice.text : null);
const memberChosen = (choice: MemberChoice) => choice.chosen;

function MemberChoiceRow({ item }: RowProps<MemberChoice>) {
  const { t } = useI18n();
  return (
    <label className="flex items-center justify-between gap-2">
      <span>{item.text}</span>
      <select
        className="min-h-11 rounded border border-gray-300 px-2"
        value={item.access}
        onChange={(event) => item.choose(item.id, event.target.value)}
        data-testid={`workgroups.create.member.${item.id}`}
      >
        <option value="">{t('workgroups.access.none')}</option>
        <option value="read">{t('workgroups.access.read')}</option>
        <option value="write">{t('workgroups.access.write')}</option>
      </select>
    </label>
  );
}

function DeviceChoiceRow({ item }: RowProps<DeviceChoice>) {
  const { t } = useI18n();
  return (
    <label className="flex min-h-11 items-center gap-2">
      <input
        type="checkbox"
        checked={item.checked}
        onChange={(event) => item.toggle(item.id, event.target.checked)}
        data-testid={`workgroups.create.device.${item.id}`}
      />
      <NoName t={t} text={item.text} id={item.id} showId={!item.labelled} />
    </label>
  );
}

interface CreateProps {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  /** The devices a platform operator retired: no choice (ADR-1006 C6). */
  readonly retired: ReadonlySet<string>;
  readonly onClose: () => void;
}

function CreateDialog({ org, state, userId, directory, retired, onClose }: CreateProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const nameId = useId();
  const platform = useStore((s) => s.orgs.platform?.state ?? null, app.store);
  // the ID is drawn once: a retry creates the same workgroup (and is "done" if the hub took the first attempt)
  const [wg] = useState(() => uuid7());
  const [name, setName] = useState('');
  const [grants, setGrants] = useState<Record<string, Access>>({});
  const [devices, setDevices] = useState<string[]>([]);
  // ADR-1085 D5: the person submits the size of the session VM; the form shows 4 first
  const [sessionVmCpus, setSessionVmCpus] = useState(SESSION_VM_CPUS_DEFAULT);
  const others = useMemo(
    () => memberRows(state, userId, directory).filter((row) => !row.isMe),
    [state, userId, directory],
  );
  const choices = useMemo(() => assignableDevices(state, platform, retired), [state, platform, retired]);
  // devices by their label (`device.profile`, read with the org's profiles), else a sentence – never an ID (ADR-073)
  useDeviceNames([org]); // pulls the org's device labels once
  const labels = useStore(selectDeviceLabels(org), app.store);
  const deviceNames = (device: string) =>
    labels.get(device) ??
    t(state.member(device)?.platformSeq == null ? 'names.device.unknown' : 'names.device.platform.unknown');
  const choose = (user: string, value: string) => {
    const next = { ...grants };
    if (value === '') delete next[user];
    else next[user] = value as Access;
    setGrants(next);
  };
  const toggle = (device: string, on: boolean) =>
    setDevices(on ? [...devices, device] : devices.filter((item) => item !== device));
  // the choices as picker items (searched by name; a filtered-out choice keeps its value)
  const members = others.map((row): MemberChoice => {
    const text = memberName(t, row);
    const access = grants[row.id];
    return {
      id: row.id,
      text,
      access: access ?? '',
      chosen: access === undefined ? null : `${text} (${t(`workgroups.access.${access}`)})`,
      choose,
    };
  });
  const deviceChoices = choices.map((device): DeviceChoice => ({
    id: device.id,
    text: deviceNames(device.id),
    labelled: labels.has(device.id),
    checked: devices.includes(device.id),
    toggle,
  }));
  return (
    <ActionDialog
      title={t('workgroups.create.title')}
      testId="workgroups.create"
      confirmLabel={t('workgroups.create.confirm')}
      ready={workgroupName(name) !== null}
      run={(progress) =>
        submitBatch(
          app.tasks,
          org,
          createWorkgroupPlan({ wg, name, grants, devices, sessionVmCpus }, app.tasks.now),
          progress,
        )
      }
      onDone={onClose}
      onClose={onClose}
    >
      <label htmlFor={nameId} className="font-medium">
        {t('workgroups.name')}
      </label>
      <input
        id={nameId}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={name}
        maxLength={200}
        onChange={(event) => setName(event.target.value)}
        data-testid="workgroups.create.name"
      />
      <p className="text-sm text-gray-700">{t('workgroups.create.note')}</p>
      <VmCpusSelect
        value={sessionVmCpus}
        onChange={setSessionVmCpus}
        label={t('workvm.size.session')}
        testId="workgroups.create.session-vm-cpus"
      />
      {members.length > 0 && (
        <fieldset className="flex flex-col gap-2">
          <legend className="font-medium">{t('workgroups.create.members')}</legend>
          <Picker
            items={members}
            getKey={choiceKey}
            text={choiceText}
            Row={MemberChoiceRow}
            testId="workgroups.create.members"
            label={t('workgroups.create.members.search')}
            chosen={memberChosen}
          />
        </fieldset>
      )}
      {deviceChoices.length > 0 && (
        <fieldset className="flex flex-col gap-2">
          <legend className="font-medium">{t('workgroups.create.devices')}</legend>
          <Picker
            items={deviceChoices}
            getKey={choiceKey}
            text={choiceText}
            Row={DeviceChoiceRow}
            testId="workgroups.create.devices"
            label={t('workgroups.create.devices.search')}
            chosen={deviceChosen}
          />
        </fieldset>
      )}
    </ActionDialog>
  );
}

function RenameDialog({
  org,
  row,
  current,
  onClose,
}: {
  readonly org: string;
  readonly row: WorkgroupRow;
  readonly current: string;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const nameId = useId();
  const [name, setName] = useState(current);
  return (
    <ActionDialog
      title={t('workgroups.rename.title')}
      testId="workgroups.rename"
      confirmLabel={t('workgroups.rename.confirm')}
      ready={workgroupName(name) !== null}
      run={() => renameWorkgroup(app.tasks, org, row.id, name)}
      onDone={onClose}
      onClose={onClose}
    >
      <label htmlFor={nameId} className="font-medium">
        {t('workgroups.name')}
      </label>
      <input
        id={nameId}
        className="min-h-11 rounded border border-gray-300 px-2"
        value={name}
        maxLength={200}
        onChange={(event) => setName(event.target.value)}
        data-testid="workgroups.rename.name"
      />
    </ActionDialog>
  );
}

/** Renames the organization; its default workgroup follows unless it was named otherwise (`renameOrg`). */
function OrgRenameDialog({
  org,
  current,
  onClose,
}: {
  readonly org: string;
  readonly current: string;
  readonly onClose: () => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const nameId = useId();
  const [name, setName] = useState(current);
  return (
    <ActionDialog
      title={t('workgroups.org-rename.title')}
      testId="workgroups.org-rename"
      confirmLabel={t('workgroups.org-rename.confirm')}
      ready={workgroupName(name) !== null}
      run={async () => {
        await renameOrg(app.tasks, org, name);
      }}
      onDone={onClose}
      onClose={onClose}
    >
      <InfoField
        info={
          <Info topic={t('workgroups.name')} testId="workgroups.org-rename.info">
            {t('workgroups.org-rename.note')}
          </Info>
        }
      >
        <div className="flex min-w-0 flex-col gap-2">
          <label htmlFor={nameId} className="font-medium">
            {t('workgroups.name')}
          </label>
          <input
            id={nameId}
            className="min-h-11 rounded border border-gray-300 px-2"
            value={name}
            maxLength={200}
            onChange={(event) => setName(event.target.value)}
            data-testid="workgroups.org-rename.name"
          />
        </div>
      </InfoField>
    </ActionDialog>
  );
}

/** Where the tasks of a workgroup run: always a device the platform chooses (rules E-78 and E-79, no default device;
 * saving clears one stored before), whether every task gets a fresh VM of its own (ADR-112), and - for an admin of
 * the organization - the size of the workgroup's session VM (`session_vm_cpus`, ADR-1085 D5: exactly the sizes on
 * offer; sent only when the admin changed it; shown read-only to everyone else). */
function PlacementDialog(props: {
  readonly row: WorkgroupRow;
  readonly admin: boolean;
  readonly onSaved: () => void;
  readonly onClose: () => void;
}) {
  const { row, admin, onSaved, onClose } = props;
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const devices = useWorkgroupDevices(row.id);
  const [perTask, setPerTask] = useState<boolean | null>(null);
  const [cpus, setCpus] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const vmPerTask = perTask ?? devices?.vmPerTask ?? false;
  const current = devices?.sessionVmCpus ?? null;
  // the dialog opens while the placement is read and has no field yet: "Cancel" takes the focus, not the (i) that
  // stands before it (this effect runs after the dialog's own)
  const cancel = useRef<HTMLButtonElement>(null);
  useEffect(() => cancel.current!.focus(), []);
  const save = async () => {
    setBusy(true);
    setCode(null);
    try {
      const changed = admin && cpus !== null && cpus !== current ? cpus : undefined;
      await setWorkgroupPlacement(app.tasks, row.id, vmPerTask, changed);
      onSaved();
    } catch (failure) {
      setCode(actionErrorCode(failure));
      setBusy(false);
    }
  };
  return (
    <Dialog title={t('workgroups.placement.title')} testId="workgroups.placement" busy={busy} onClose={onClose}>
      <InfoRow
        info={
          <Info topic={t('workgroups.placement.auto')} testId="workgroups.placement.info">
            {t('workgroups.placement.note')}
          </Info>
        }
      >
        <p className="text-sm">{t('workgroups.placement.auto')}</p>
      </InfoRow>
      {devices === null && <p data-testid="workgroups.placement.loading">{t('workgroups.placement.loading')}</p>}
      {devices !== null && (
        <InfoField
          info={
            <Info topic={t('workgroups.placement.vm_per_task')} testId="workgroups.placement.vm_per_task.info">
              {t('workgroups.placement.vm_per_task_note')}
            </Info>
          }
        >
          <label className="flex min-h-11 items-center gap-2 text-sm font-medium">
            <input
              type="checkbox"
              checked={vmPerTask}
              disabled={busy}
              onChange={(event) => setPerTask(event.target.checked)}
              data-testid="workgroups.placement.vm_per_task"
            />
            {t('workgroups.placement.vm_per_task')}
          </label>
        </InfoField>
      )}
      {devices !== null && admin && (cpus ?? current) !== null && (
        <div className="flex flex-col gap-1">
          <VmCpusSelect
            value={(cpus ?? current)!}
            onChange={setCpus}
            disabled={busy}
            label={t('workvm.size.session')}
            note={t('workvm.size.session.note')}
            testId="workgroups.placement.session-vm-cpus"
          />
        </div>
      )}
      {devices !== null && !admin && current !== null && (
        <p className="text-sm" data-testid="workgroups.placement.session-vm-cpus.shown">
          {t('workvm.size.session')}: {t('workvm.size.option', { cpus: current })}
        </p>
      )}
      {/* saving clears the stored default for good (nobody can store one again): a warning, never behind the (i) */}
      {devices?.stale === true && (
        <p className="text-sm text-amber-800" data-testid="workgroups.placement.clears">
          {t('workgroups.placement.clears')}
        </p>
      )}
      {code !== null && (
        <p role="alert" className="text-red-800" data-testid="workgroups.placement.error" data-code={code}>
          {error(code).title}
        </p>
      )}
      <div className="flex flex-wrap gap-4">
        <button
          type="button"
          className={PRIMARY}
          disabled={busy || devices === null}
          onClick={() => void save()}
          data-testid="workgroups.placement.save"
        >
          {t('workgroups.placement.save')}
        </button>
        <button
          ref={cancel}
          type="button"
          className={BUTTON}
          disabled={busy}
          onClick={onClose}
          data-testid="workgroups.placement.cancel"
        >
          {t('workgroups.placement.cancel')}
        </button>
      </div>
    </Dialog>
  );
}

/** The row's placement as the hub serves it (`effective_placement`: "Automatic" for null, else the device and VM; a
 * default stored before rule E-78 named as no longer applied; a test workgroup marked). */
function PlacementLine({ org, devices }: { readonly org: string; readonly devices: WorkgroupDevices }) {
  const { t } = useI18n();
  const name = useDeviceNames([org]);
  const placement = devices.effective;
  const hint = devices.devices.find((item) => item.device_id === placement?.device_id)?.name_hint;
  const text =
    placement === null
      ? t('workgroups.placement.auto')
      : [name(placement.device_id, hint), ...(placement.vm_id === null ? [] : [placement.vm_id])].join(' · ');
  return (
    <span data-testid="workgroups.item.placement" data-device={placement?.device_id ?? ''}>
      {/* the column's head names what the cell holds: the device (or "Automatic") without a prefix */}
      {text}
      {devices.stale && <span data-testid="workgroups.item.stale">{` · ${t('workgroups.placement.stale')}`}</span>}
      {devices.vmPerTask && (
        <span data-testid="workgroups.item.vm_per_task">{` · ${t('workgroups.placement.vm_per_task')}`}</span>
      )}
    </span>
  );
}

/** The confirmation of "Switch now" with its preview: which paused sessions move along. */
function VmSwitchDialog({
  vm,
  run,
  onDone,
  onClose,
}: {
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
      <p data-testid="workgroups.vm-switch.dialog.sessions">
        {vm.upgrade.sessions.length === 0
          ? t('workgroups.vm-switch.sessions.none')
          : t('workgroups.vm-switch.sessions', {
              count: vm.upgrade.sessions.length,
              ids: vm.upgrade.sessions.map(shortId).join(', '),
            })}
      </p>
      <WithoutStateList upgrade={vm.upgrade} />
    </ActionDialog>
  );
}

/** In the confirmation of "Switch now": the sessions that continue without the state of the old VM (HOT-24). */
function WithoutStateList({ upgrade }: { readonly upgrade: OutdatedVm['upgrade'] }) {
  const { t } = useI18n();
  const now = useNow(false);
  const items = upgrade.without_state;
  if (items.length === 0) return null;
  return (
    <div className="text-amber-800" data-testid="workgroups.vm-switch.dialog.without">
      <p>{t('workgroups.vm-switch.without')}</p>
      <ul className="list-disc pl-6">
        {items.map((item) => (
          <li key={item.session_id} data-testid="workgroups.vm-switch.dialog.without.item">
            {item.checkpoint_at === null ? (
              t('workgroups.vm-switch.without.fresh', { session: shortId(item.session_id) })
            ) : (
              <TimeSentence
                text={(time) => t('workgroups.vm-switch.without.saved', { session: shortId(item.session_id), time })}
                at={Date.parse(item.checkpoint_at)}
                variant="exact"
                now={now}
                testId="workgroups.vm-switch.dialog.without.time"
              />
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The outdated VMs of a workgroup and why each waits (ADR-093); "Switch now" of each is an item of the row menu. */
function VmSwitchList(props: {
  readonly devices: WorkgroupDevices;
  readonly requested: Readonly<Record<string, string>>;
}) {
  const { devices, requested } = props;
  const { t } = useI18n();
  const now = useNow(false);
  // a time in a sentence: the exact local time ("since", "at"), the kit's look of a time
  const timeIn = (at: string, testId: string, text: (time: string) => string) => (
    <TimeSentence text={text} at={Date.parse(at)} variant="exact" now={now} testId={testId} />
  );
  const vms = outdatedVms(devices.devices);
  if (vms.length === 0) return null;
  return (
    <ul className="flex flex-col gap-2 text-sm" data-testid="workgroups.vm-switch">
      {vms.map((vm) => {
        const status = vm.upgrade.status;
        const at = requested[vm.vm_id];
        return (
          <li
            key={vm.vm_id}
            className="flex flex-col gap-1"
            data-testid="workgroups.vm-switch.item"
            data-vm={vm.vm_id}
            data-status={status}
          >
            <span>{t('workgroups.vm-switch.line', { vm: vm.vm_id, golden: vm.upgrade.golden_version })}</span>
            {status === 'moves' && <span>{t('workgroups.vm-switch.moves')}</span>}
            {status === 'switching' && <span>{t('workgroups.vm-switch.switching')}</span>}
            {status === 'held' &&
              vm.upgrade.holds.map((hold) => (
                <span
                  key={`${hold.reason}.${hold.session_id ?? ''}`}
                  className="text-amber-800"
                  data-testid="workgroups.vm-switch.hold"
                  data-reason={hold.reason}
                >
                  {timeIn(hold.since, 'workgroups.vm-switch.hold.time', (time) =>
                    t(`workgroups.vm-switch.hold.${hold.reason}`, {
                      session:
                        hold.session_id === null ? t('workgroups.vm-switch.session.none') : shortId(hold.session_id),
                      time,
                    }),
                  )}
                </span>
              ))}
            {at !== undefined && (
              <span data-testid="workgroups.vm-switch.requested">
                {timeIn(at, 'workgroups.vm-switch.requested.time', (time) =>
                  t('workgroups.vm-switch.requested', { time }),
                )}
              </span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** Where the tasks of a workgroup the viewer reads run, and its outdated VMs (one hub read per row). */
function PlaceCell({ item }: { readonly item: WorkgroupEntry }) {
  const { org, row, version, requested, onDevices } = item;
  const devices = useWorkgroupDevices(row.id, version);
  // the row menu offers "Switch now" for the outdated VMs this read names
  useEffect(() => {
    if (devices !== null) onDevices(row.id, devices);
  }, [devices, row.id, onDevices]);
  if (devices === null) return null;
  return (
    <span className="flex min-w-0 flex-col gap-1 text-sm text-gray-600">
      <PlacementLine org={org} devices={devices} />
      <VmSwitchList devices={devices} requested={requested} />
    </span>
  );
}

/** What a workgroup row shows: the row, the org (for the link) and the viewer's rights. */
interface WorkgroupEntry {
  readonly org: string;
  readonly row: WorkgroupRow;
  readonly admin: boolean;
  /** `wg:write`: the user marks the workgroup a test workgroup and clears a default device stored before rule E-78
   * (`PUT /v1/workgroups/{wg}/placement` with no device). */
  readonly writer: boolean;
  /** Changes after the placement dialog saved (the row reads it again). */
  readonly version: number;
  /** When a switch of a VM was requested here (VM ID -> time). */
  readonly requested: Readonly<Record<string, string>>;
  readonly onOpen: (open: Open) => void;
  /** The workgroup's devices as its row read them (null before), for "Switch now" in the row menu. */
  readonly devices: WorkgroupDevices | null;
  readonly onDevices: (wg: string, devices: WorkgroupDevices) => void;
}

/** The columns of the workgroups' card table: the name (a link for a workgroup the viewer reads), the viewer's access
 *  with "Default" and "Archived" as words, the devices, where its tasks run (left out on a phone) and the row menu. */
function useWorkgroupColumns(): readonly Column<WorkgroupEntry>[] {
  const { t } = useI18n();
  return useMemo((): readonly Column<WorkgroupEntry>[] => {
    const name = (row: WorkgroupRow) => row.name ?? t('workgroups.unnamed');
    const access = (row: WorkgroupRow) =>
      [
        t(`workgroups.access.${row.myAccess ?? 'none'}`),
        ...(row.isDefault ? [t('workgroups.default')] : []),
        ...(row.archived ? [t('workgroups.archived')] : []),
      ].join(' · ');
    return [
      {
        id: 'name',
        header: t('workgroups.column.name'),
        kind: 'title',
        sortable: true,
        sortValue: (item) => name(item.row),
        cell: ({ org, row }) =>
          row.myAccess === null ? (
            <span data-testid="workgroups.item.name">{name(row)}</span>
          ) : (
            <Link
              className={ROW_HIT}
              to={`/o/${encodeURIComponent(org)}/w/${encodeURIComponent(row.id)}`}
              data-testid="workgroups.item.name"
            >
              {name(row)}
            </Link>
          ),
      },
      {
        id: 'access',
        header: t('workgroups.column.access'),
        kind: 'status',
        sortable: true,
        sortValue: (item) => access(item.row),
        cell: ({ row }) => (
          <span className="text-sm">
            <span data-testid="workgroups.item.access">{t(`workgroups.access.${row.myAccess ?? 'none'}`)}</span>
            {row.isDefault && <span data-testid="workgroups.item.default">{` · ${t('workgroups.default')}`}</span>}
            {row.archived && <span data-testid="workgroups.item.archived">{` · ${t('workgroups.archived')}`}</span>}
          </span>
        ),
      },
      {
        id: 'devices',
        header: t('workgroups.column.devices'),
        kind: 'num',
        sortable: true,
        sortValue: (item) => item.row.devices.length,
        cell: ({ row }) => (
          <span
            data-testid="workgroups.item.devices"
            aria-label={t('workgroups.devices', { count: row.devices.length })}
          >
            {row.devices.length}
            <span className="md:hidden" aria-hidden="true">{` ${t('workgroups.column.devices')}`}</span>
          </span>
        ),
      },
      {
        id: 'place',
        header: t('workgroups.column.place'),
        kind: 'extra',
        cell: (item) => (item.row.myAccess === null ? null : <PlaceCell item={item} />),
      },
      {
        id: 'menu',
        header: t('workgroups.column.actions'),
        kind: 'menu',
        cell: ({ row, admin, writer, onOpen, devices }) => {
          const items: RowMenuItem[] = [];
          // "Switch now" of each outdated VM the row's read names, but one that switches already (ADR-093)
          for (const vm of devices === null ? [] : outdatedVms(devices.devices))
            if (vm.upgrade.status !== 'switching')
              items.push({
                id: `vm-switch-${vm.vm_id}`,
                label: t('workgroups.vm-switch.item', { vm: vm.vm_id }),
                onSelect: () => onOpen({ kind: 'vm-switch', row, vm }),
                testId: 'workgroups.vm-switch.open',
              });
          if (admin && !row.archived)
            items.push({
              id: 'rename',
              label: t('workgroups.rename.open'),
              onSelect: () => onOpen({ kind: 'rename', row }),
              testId: 'workgroups.item.rename',
            });
          if (writer)
            items.push({
              id: 'placement',
              label: t('workgroups.placement.open'),
              onSelect: () => onOpen({ kind: 'placement', row }),
              testId: 'workgroups.placement.open',
            });
          if (admin && !row.archived && !row.isDefault)
            items.push({
              id: 'archive',
              label: t('workgroups.archive.open'),
              onSelect: () => onOpen({ kind: 'archive', row }),
              danger: true,
              testId: 'workgroups.item.archive',
            });
          return <RowMenu name={name(row)} items={items} testId="workgroups.item.menu" />;
        },
      },
    ];
  }, [t]);
}

const workgroupKey = (entry: WorkgroupEntry) => entry.row.id;
const workgroupAttributes = (entry: WorkgroupEntry) => ({ 'data-testid': 'workgroups.item', 'data-wg': entry.row.id });

const NONE_REQUESTED: Readonly<Record<string, string>> = {};
const NO_DEVICES: ReadonlyMap<string, WorkgroupDevices> = new Map();

/** The workgroup rows in the order of `workgroupRows` (default first, archived last), windowed. */
export function WorkgroupList(props: {
  readonly org: string;
  readonly rows: readonly WorkgroupRow[];
  readonly admin: boolean;
  /** `wg:write` of the user (marks a workgroup a test workgroup and clears a default device stored before rule E-78,
   * `PUT /v1/workgroups/{wg}/placement` with no device). */
  readonly writable: (wg: string) => boolean;
  /** Changes after the placement dialog saved (the rows read it again). */
  readonly version: number;
  readonly requested?: Readonly<Record<string, string>>;
  readonly onOpen: (open: Open) => void;
}) {
  const { org, rows, admin, writable, version, requested = NONE_REQUESTED, onOpen } = props;
  // the devices each shown row read (its "Where tasks run" cell), for "Switch now" in its row menu
  const [loaded, setLoaded] = useState<ReadonlyMap<string, WorkgroupDevices>>(NO_DEVICES);
  const onDevices = useCallback(
    (wg: string, devices: WorkgroupDevices) =>
      setLoaded((before) => (before.get(wg) === devices ? before : new Map(before).set(wg, devices))),
    [],
  );
  const entries = useMemo(
    () =>
      rows.map((row): WorkgroupEntry => ({
        org,
        row,
        admin,
        writer: writable(row.id),
        version,
        requested,
        onOpen,
        devices: loaded.get(row.id) ?? null,
        onDevices,
      })),
    [org, rows, admin, writable, version, requested, onOpen, loaded, onDevices],
  );
  const { t, locale } = useI18n();
  const columns = useWorkgroupColumns();
  const sorted = useTableSort(columns, entries, { locale });
  const window = useRowWindow(sorted.rows);
  return (
    <>
      <Card title={t('workgroups.title')} count={rows.length} testId="workgroups.card">
        <ResponsiveTable
          label={t('workgroups.title')}
          columns={columns}
          rows={window.rows}
          limit={window.rows.length}
          getKey={workgroupKey}
          sort={sorted.sort}
          onSort={sorted.onSort}
          rowAttributes={workgroupAttributes}
          empty={t('workgroups.empty')}
          listId="workgroups"
          testId="workgroups.list"
        />
      </Card>
      <WindowMoves
        window={window}
        above="workgroups.list.above"
        below="workgroups.list.more"
        testId="workgroups.list"
      />
    </>
  );
}

export function WorkgroupsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const [open, setOpen] = useState<Open | null>(null);
  const [version, setVersion] = useState(0);
  const [requested, setRequested] = useState<Readonly<Record<string, string>>>(NONE_REQUESTED);
  // the devices a platform operator retired are in no count and no choice (ADR-1006 C6)
  const retired = useRetiredDevices(org, state === null ? null : state.head);
  // rebuilt only when the verified log, the user, the names or the retired devices change, not on every render
  const rows = useMemo(
    () => (state === null || userId === null ? [] : workgroupRows(state, userId, directory, retired)),
    [state, userId, directory, retired],
  );
  const admin = state !== null && userId !== null && canManage(state, userId);
  // a unique name belongs to its organization for ever: its dialog, with what was typed and the confirmation of the
  // removal, ends when the address moves to another organization (Back, a push message) or the user is no admin any
  // more, so it never saves for an organization it was not opened for (state derived during render)
  if (open?.kind === 'unique-name' && (open.org !== org || !admin)) setOpen(null);
  if (state === null) {
    return (
      <p className="p-4" data-testid="workgroups.loading">
        {t('workgroups.loading')}
      </p>
    );
  }
  if (userId === null || state.member(userId) === null) {
    return (
      <p className="p-4" data-testid="workgroups.not-found">
        {t('workgroups.not-found')}
      </p>
    );
  }
  // a dialog closes itself alone: a change still saving when the page moved on never closes the one opened since
  const close = () => setOpen((now) => (now === open ? null : now));
  // the prototype's head: "Create workgroup" and "Rename organization" as outlined buttons, "Unique name" beside them
  const tools = admin ? (
    <>
      <button
        type="button"
        className={BUTTON}
        aria-haspopup="dialog"
        onClick={() => setOpen({ kind: 'create' })}
        data-testid="workgroups.create.open"
      >
        {t('workgroups.create.open')}
      </button>
      <button
        type="button"
        className={BUTTON}
        onClick={() => setOpen({ kind: 'org-rename' })}
        data-testid="workgroups.org-rename.open"
      >
        {t('workgroups.org-rename.open')}
      </button>
      <button
        type="button"
        className={BUTTON}
        aria-haspopup="dialog"
        onClick={() => setOpen({ kind: 'unique-name', org })}
        data-testid="workgroups.unique-name.open"
      >
        {t('workgroups.unique-name.open')}
      </button>
    </>
  ) : undefined;
  return (
    <Page head={<PageHead title={t('workgroups.title')} tools={tools} />} testId="workgroups.screen">
      <WorkgroupList
        org={org}
        rows={rows}
        admin={admin}
        writable={(wg) => state.canWriteWg(userId, wg)}
        version={version}
        requested={requested}
        onOpen={setOpen}
      />
      {open?.kind === 'create' && (
        <CreateDialog org={org} state={state} userId={userId} directory={directory} retired={retired} onClose={close} />
      )}
      {open?.kind === 'placement' && (
        <PlacementDialog
          row={open.row}
          admin={admin}
          onSaved={() => {
            setVersion((n) => n + 1);
            close();
          }}
          onClose={close}
        />
      )}
      {open?.kind === 'vm-switch' && (
        <VmSwitchDialog
          vm={open.vm}
          run={async () => {
            const answer = await requestVmSwitch(app.tasks, open.row.id, open.vm.vm_id);
            if (answer.requested_at !== null) {
              const at = answer.requested_at;
              setRequested((before) => ({ ...before, [open.vm.vm_id]: at }));
            }
          }}
          onDone={() => {
            setVersion((n) => n + 1);
            close();
          }}
          onClose={close}
        />
      )}
      {open?.kind === 'org-rename' && <OrgRenameDialog org={org} current={directory.orgName ?? ''} onClose={close} />}
      {open?.kind === 'unique-name' && <UniqueNameDialog org={open.org} onClose={close} />}
      {open?.kind === 'rename' && (
        <RenameDialog org={org} row={open.row} current={open.row.name ?? ''} onClose={close} />
      )}
      {open?.kind === 'archive' && (
        <ActionDialog
          title={t('workgroups.archive.title', { name: open.row.name ?? t('workgroups.unnamed') })}
          testId="workgroups.archive"
          confirmLabel={t('workgroups.archive.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, archivePlan(open.row.id), progress)}
          onDone={close}
          onClose={close}
        >
          <p>{t('workgroups.archive.body')}</p>
        </ActionDialog>
      )}
    </Page>
  );
}
