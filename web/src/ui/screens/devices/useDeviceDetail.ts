// What the detail of a device reads while it is open (06-web.md section 7.3, section 12.3c C3): the device with its
// first ten VMs and, of each opened VM alone, its first ten sessions with ten work VMs of each
// (`core/monitoring/device.ts`); each again every `POLL_MS`, when a device was retired and after a reconnect. Live: the `metrics` frames of the org's channel reach what
// was read through the store (`showEntities`).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { loadDevice, loadVmSessions, withSessions } from '../../../core/monitoring/device';
import type { Entities } from '../../../core/monitoring/overview';
import { showEntities } from '../../../core/store/slices/monitoring';
import { sendErrorCode } from '../../../core/tasks/send';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useRetirements } from '../../hooks/useDeviceRound';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { sessionsKey } from '../monitoring/tree';
import { POLL_MS, type TreeData, useTreeData } from '../monitoring/view';

/** What the reads of opened VMs report to. */
export interface OpenVmReads {
  /** The VMs whose sessions are open: each has its own read (`useVmSessions`). */
  readonly openVms: readonly string[];
  /** Raised for every further read. */
  readonly turn: number;
  /** Takes the sessions read of a VM. */
  readonly onSessions: (vm: string, read: Entities) => void;
  readonly onFailed: (vm: string, error: unknown) => void;
}

export interface DeviceDetailData extends TreeData, OpenVmReads {
  /** Why the newest read of the device failed, or that of an open VM; null while all of them succeeded. */
  readonly code: string | null;
}

const NO_SESSIONS: ReadonlyMap<string, Entities> = new Map();
const NO_CODES: ReadonlyMap<string, string> = new Map();
const NO_VMS: readonly string[] = [];

/** The sessions read of the opened VMs, and per VM why its newest read failed: the answer of one VM says nothing about
 *  the failure of another. */
export function useOpenSessions() {
  const [sessions, setSessions] = useState(NO_SESSIONS);
  const [codes, setCodes] = useState(NO_CODES);
  const onSessions = useCallback((vm: string, found: Entities) => {
    setSessions((before) => new Map(before).set(vm, found));
    setCodes((before) => (before.has(vm) ? new Map([...before].filter(([other]) => other !== vm)) : before));
  }, []);
  const onFailed = useCallback(
    (vm: string, error: unknown) => setCodes((before) => new Map(before).set(vm, sendErrorCode(error))),
    [],
  );
  return { sessions, codes, onSessions, onFailed };
}

/** The first failure among the open VMs. */
export const openCode = (openVms: readonly string[], codes: ReadonlyMap<string, string>): string | null =>
  openVms.map((vm) => codes.get(vm)).find((code) => code !== undefined) ?? null;

/** The tree of the entities a page read, kept live by the `metrics` frames while it stands, with its opened VMs. */
export function useShownTree(org: string, entities: Entities | null): TreeData & Pick<OpenVmReads, 'openVms'> {
  const { app } = useAppEnv();
  useEffect(() => app.watchMonitoring(org), [app, org]);
  useEffect(() => showEntities(app.store, org, entities), [app, org, entities]);
  useEffect(() => () => showEntities(app.store, org, null), [app, org]);
  const shown = useStore((state) => state.monitoring.shown, app.store);
  const data = useTreeData(org, shown?.org === org ? shown.entities : null);
  const { input } = data;
  const openVms = useMemo(
    () =>
      input === null
        ? NO_VMS
        : [...input.tree.devices.flatMap((node) => node.vms), ...input.tree.vms]
            .map((found) => found.vm.vm_id)
            .filter((vm) => input.opened.has(sessionsKey(vm))),
    [input],
  );
  return { ...data, openVms };
}

export function useDeviceDetail(org: string, device: string): DeviceDetailData {
  const { app } = useAppEnv();
  const [again, setAgain] = useState(0);
  const turn = again + useRetirements(app.store);
  const [read, setRead] = useState<Entities | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const { sessions, codes, onSessions, onFailed } = useOpenSessions();
  useFreshReload(app.store, () => setAgain((value) => value + 1), POLL_MS);
  useEffect(() => {
    let current = true;
    loadDevice(app.tasks, org, device, OVERVIEW_LIMIT).then(
      (found) => {
        if (!current) return;
        setRead(found);
        setFailure(null);
      },
      (error: unknown) => current && setFailure(sendErrorCode(error)),
    );
    return () => {
      current = false;
    };
  }, [app, org, device, turn]);
  const entities = useMemo(() => (read === null ? null : withSessions(read, sessions)), [read, sessions]);
  const data = useShownTree(org, entities);
  return { ...data, turn, code: failure ?? openCode(data.openVms, codes), onSessions, onFailed };
}

/** Reads the first sessions of an opened VM, again with every `turn` of the page. */
export function useVmSessions(org: string, vm: string, data: OpenVmReads): void {
  const { app } = useAppEnv();
  const { turn, onSessions, onFailed } = data;
  useEffect(() => {
    let current = true;
    loadVmSessions(app.tasks, org, vm, OVERVIEW_LIMIT).then(
      (found) => current && onSessions(vm, found),
      (error: unknown) => current && onFailed(vm, error),
    );
    return () => {
      current = false;
    };
  }, [app, org, vm, turn, onSessions, onFailed]);
}

/** The read of an opened VM's sessions: nothing to see of its own. */
export function OpenVm(props: { readonly org: string; readonly vm: string; readonly data: OpenVmReads }) {
  useVmSessions(props.org, props.vm, props.data);
  return null;
}
