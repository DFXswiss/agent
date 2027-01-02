// What the pages of the devices of an organization share (06-web.md section 7.3): the verified log of the organization
// with the viewer's rights and the device labels, the hub's device list read page by page, the dialogs of an admin's
// actions, and what stands in place of a page while the log is not read or the viewer is no member.
//
// The hub's list is read again whenever the verified log changes (a device enrolled live, an assignment), at once on
// every live frame `device_retired` and after every reconnect of the live channel (`useDeviceRound`) and - where a page
// shows presence - every `POLL_MS`, only while the tab is visible (a hidden tab spends no requests of the rate limit); it
// reads again when it is shown. A re-read covers the pages loaded so far. A list whose last read failed is
// read again at the same pace also where no presence is shown, so one failure never stays on the page.
import '../../../core/i18n/lazy/devices';
import '../../../core/i18n/lazy/platform-fleet';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { keyRing, submitBatch } from '../../../core/org/batch';
import { labelUnnamedDevicesOnce } from '../../../core/org/device-names';
import {
  canAssignToOrg,
  canManageDevices,
  DEVICE_PROFILE,
  type DeviceQuery,
  type DeviceRow,
  deviceRows,
  type HubDevice,
  loadOrgDevices,
  selectDeviceLabels,
  unassignOrgPlan,
  unassignPlan,
  unpairPlan,
} from '../../../core/org/devices';
import { DEVICE_RETIREMENT, type Retired } from '../../../core/platform/fleet';
import { pullOnce } from '../../../core/tasks/pull';
import { featureOn } from '../../../core/work/features';
import { useDeviceRound } from '../../hooks/useDeviceRound';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { ActionDialog } from '../members/ActionDialog';
import { Dialog } from '../members/Dialog';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { AddDeviceDialog } from './AddDevice';
import type { CardContext, Open } from './DeviceCard';
import { AssignOrgDialog, AssignPlatformDialog, AssignToWorkgroupDialog, RenameDialog } from './dialogs';
import { deviceName } from './parts';
import { RetireDialog, RetiredCounts } from './RetireDialog';

/** Presence is re-read this often (the hub's online window is 30 s). */
export const POLL_MS = 15_000;

const hubKey = (row: HubDevice) => row.device_id;

/** Counts up every `POLL_MS` while the tab is visible and whenever it is shown again; stands still without `active`. */
function useTick(active: boolean): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    const next = () => {
      if (document.visibilityState === 'visible') setTick((n) => n + 1);
    };
    const timer = setInterval(next, POLL_MS);
    document.addEventListener('visibilitychange', next);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', next);
    };
  }, [active]);
  return tick;
}

/** The hub's device list of `query` (a constant of its module), page by page (module comment); `poll`: the page shows
 *  the presence of these devices. */
export function useHubDevices(
  org: string,
  head: string | null,
  query: DeviceQuery,
  poll: boolean,
): PagedList<HubDevice> {
  const { app } = useAppEnv();
  const [failed, setFailed] = useState(false);
  const tick = useTick(poll || failed);
  const read = useCallback((before: string | null) => loadOrgDevices(app.tasks, org, before, query), [app, org, query]);
  const round = useDeviceRound(app.store);
  const list = usePagedList(read, hubKey, `${head}/${round}/${tick}`, head !== null);
  // the tick stands before the list it reads: the state follows the outcome of the last read in the same render
  if (failed !== (list.code !== null)) setFailed(list.code !== null);
  return list;
}

/** The organization of a page of the devices as the verified log and the viewer's rights show it. `label` (the full list
 *  alone): an admin's client also labels the devices without a label, once per org and sign-in (`device-names.ts`): that
 *  job reads the whole device list, which no other page of the devices asks for (06-web.md section 12.3c C3). */
export function useDeviceOrg(org: string, label = false) {
  const { app } = useAppEnv();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const labels = useStore(selectDeviceLabels(org), app.store);
  // the verified platform log (grants and certifications re-render the screen)
  const verified = useStore((s) => s.orgs.platform?.state ?? null, app.store);
  const ready = state !== null;
  useEffect(() => {
    if (!ready) return;
    pullOnce(app.tasks, org, org, { kinds: [DEVICE_PROFILE] }).catch(() => 0);
    if (label) void labelUnnamedDevicesOnce(app.tasks, org);
  }, [app, org, ready, label]);
  // the platform log is verified by the log job of an org; a fresh session may not have run it yet
  const platformMissing = ready && verified === null;
  useEffect(() => {
    if (platformMissing) app.tasks.refreshLog(org).catch(() => false);
  }, [app, org, platformMissing]);
  const [open, setOpen] = useState<Open | null>(null);
  const member = state !== null && userId !== null && state.member(userId) !== null;
  const admin = member && canManageDevices(state, userId!);
  const toOrg = admin && canAssignToOrg(state!, keyRing(app.store, org));
  const retirement = useStore((s) => featureOn(s.config.config, DEVICE_RETIREMENT), app.store);
  const retire = admin && retirement;
  const names = directory.workgroups;
  const context = useMemo(
    (): CardContext => ({ admin, toOrg, retire, names, onOpen: setOpen }),
    [admin, toOrg, retire, names],
  );
  // a retirement changes the hub's lists and not the log: with each one of this page its lists are read again at once,
  // also while its live channel is down; every other open page learns of it by the frame (`useHubDevices`)
  const [retirements, setRetirements] = useState(0);
  const onRetired = useCallback((name: string, result: Retired) => {
    setRetirements((n) => n + 1);
    setOpen({ kind: 'retired', name, result });
  }, []);
  const head = state === null ? null : `${state.head}/${retirements}`;
  return { org, state, head, directory, labels, verified, member, admin, context, open, setOpen, onRetired };
}

export type DeviceOrg = ReturnType<typeof useDeviceOrg>;

const NO_HUB: readonly HubDevice[] = [];

/** The device `id` of the verified log with what the hub's list says of it (null: the organization has none, or it is
 *  `retired`), and why the last read failed. The hub is asked for that one device alone (`device`), however long ago it
 *  was enrolled. Nothing is read while `active` is false (no row then). */
export function useOneDevice(
  view: DeviceOrg,
  id: string,
  active = true,
): { readonly row: DeviceRow | null; readonly retired: boolean; readonly code: string | null } {
  const { org, state, verified, labels } = view;
  const query = useMemo((): DeviceQuery => ({ device: id, limit: 1 }), [id]);
  const hub = useHubDevices(org, active ? view.head : null, query, active);
  const hubRows = hub.rows ?? NO_HUB;
  const row = useMemo(
    () =>
      state === null || !active
        ? null
        : (deviceRows(state, verified, hubRows, labels).find((found) => found.id === id) ?? null),
    [state, verified, hubRows, labels, id, active],
  );
  const retired = hubRows.some((found) => found.device_id === id && (found.retired ?? null) !== null);
  return { row, retired, code: hub.code };
}

/** Why the hub's list of the devices could not be read. */
export function HubFailure({ code }: { readonly code: string | null }) {
  const { error } = useI18n();
  if (code === null) return null;
  return (
    <p role="alert" className="text-red-800" data-testid="devices.error" data-code={code}>
      {error(code).title}
    </p>
  );
}

/** What stands in place of a page of one device the organization does not have, or that was `retired`. */
export function DeviceGone({ retired }: { readonly retired: boolean }) {
  const { t } = useI18n();
  return retired ? (
    <p className="p-4" role="status" data-testid="devices.device.retired">
      {t('devices.device.retired')}
    </p>
  ) : (
    <p className="p-4" data-testid="devices.device.not-found">
      {t('devices.device.not-found')}
    </p>
  );
}

/** What stands in place of a page of the devices: the log is not read yet, or the viewer is no member. */
export function DevicesClosed({ view }: { readonly view: DeviceOrg }) {
  const { t } = useI18n();
  return view.state === null ? (
    <p className="p-4" data-testid="devices.loading">
      {t('devices.loading')}
    </p>
  ) : (
    <p className="p-4" data-testid="devices.not-found">
      {t('devices.not-found')}
    </p>
  );
}

/** The dialog of the action a page opened (`view.setOpen`), none while nothing is open. */
export function DeviceDialogs({ view }: { readonly view: DeviceOrg }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { org, directory, open } = view;
  if (open === null) return null;
  const state = view.state!;
  const onClose = () => view.setOpen(null);
  switch (open.kind) {
    case 'add':
      return <AddDeviceDialog org={org} state={state} directory={directory} onClose={onClose} />;
    case 'assign':
      return <AssignPlatformDialog org={org} state={state} directory={directory} onClose={onClose} />;
    case 'to-wg':
      return <AssignToWorkgroupDialog org={org} row={open.row} state={state} directory={directory} onClose={onClose} />;
    case 'rename':
      return <RenameDialog org={org} row={open.row} onClose={onClose} />;
    case 'assign-org':
      return <AssignOrgDialog org={org} row={open.row} onClose={onClose} />;
    case 'unassign-org':
      return (
        <ActionDialog
          title={t('devices.unassign-org.title', { name: deviceName(t, open.row) })}
          testId="devices.unassign-org"
          confirmLabel={t('devices.unassign-org.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, unassignOrgPlan(open.row.id), progress)}
          onDone={onClose}
          onClose={onClose}
        >
          <p>{t('devices.unassign-org.body')}</p>
        </ActionDialog>
      );
    case 'unassign':
      return (
        <ActionDialog
          title={t('devices.unassign.title', {
            name: deviceName(t, open.row),
            wg: directory.workgroups.get(open.wg) ?? t('devices.wg.unnamed'),
          })}
          testId="devices.unassign"
          confirmLabel={t('devices.unassign.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, unassignPlan(open.row.id, open.wg), progress)}
          onDone={onClose}
          onClose={onClose}
        >
          <p>{t('devices.unassign.body')}</p>
        </ActionDialog>
      );
    case 'unpair':
      return (
        <ActionDialog
          title={t('devices.unpair.title', { name: deviceName(t, open.row) })}
          testId="devices.unpair"
          confirmLabel={t('devices.unpair.confirm')}
          danger
          run={(progress) => submitBatch(app.tasks, org, unpairPlan(open.row.id), progress)}
          onDone={onClose}
          onClose={onClose}
        >
          <p>{t('devices.unpair.body')}</p>
        </ActionDialog>
      );
    case 'retire': {
      const name = deviceName(t, open.row);
      return (
        <RetireDialog
          device={open.row.id}
          kind={open.row.kind}
          name={name}
          onRetired={(result) => view.onRetired(name, result)}
          onClose={onClose}
        />
      );
    }
    case 'retired':
      return (
        <Dialog
          title={t(open.result.changed ? 'platform-fleet.retired.done' : 'platform-fleet.retired.already', {
            name: open.name,
          })}
          testId="devices.retire.result"
          onClose={onClose}
          dismiss={t('devices.close')}
        >
          <RetiredCounts result={open.result} />
          {open.result.owed.org_removal.length > 0 && (
            <p data-testid="devices.retire.result.owed">{t('platform-fleet.retired.org')}</p>
          )}
        </Dialog>
      );
  }
}
