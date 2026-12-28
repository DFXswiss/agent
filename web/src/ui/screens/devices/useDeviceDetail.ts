// What the detail of a device reads while it is open (06-web.md section 7.3, section 12.3c C3): the device with its
// first ten VMs and, of each opened VM alone, its first ten sessions with ten work VMs of each
// (`core/monitoring/device.ts`); each again every `POLL_MS`. Live: the `metrics` frames of the org's channel reach what
// was read through the store (`showEntities`).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { loadDevice, loadVmSessions, withSessions } from '../../../core/monitoring/device';
import type { Entities } from '../../../core/monitoring/overview';
import { showEntities } from '../../../core/store/slices/monitoring';
import { sendErrorCode } from '../../../core/tasks/send';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { sessionsKey } from '../monitoring/tree';
import { POLL_MS, type TreeData, useTreeData } from '../monitoring/view';

export interface DeviceDetailData extends TreeData {
  /** The VMs whose sessions are open: each has its own read (`useVmSessions`). */
  readonly openVms: readonly string[];
  /** Raised for every further read. */
  readonly turn: number;
  /** Why the newest read failed, null after one that did not. */
  readonly code: string | null;
  /** Takes the sessions read of a VM. */
  readonly onSessions: (vm: string, read: Entities) => void;
  readonly onFailed: (error: unknown) => void;
}

const NO_SESSIONS: ReadonlyMap<string, Entities> = new Map();
const NO_VMS: readonly string[] = [];

export function useDeviceDetail(org: string, device: string): DeviceDetailData {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const [read, setRead] = useState<Entities | null>(null);
  const [sessions, setSessions] = useState(NO_SESSIONS);
  const [code, setCode] = useState<string | null>(null);
  const onFailed = useCallback((error: unknown) => setCode(sendErrorCode(error)), []);
  const onSessions = useCallback((vm: string, found: Entities) => {
    setSessions((before) => new Map(before).set(vm, found));
    setCode(null);
  }, []);
  useEffect(() => app.watchMonitoring(org), [app, org]);
  useFreshReload(app.store, () => setTurn((value) => value + 1), POLL_MS);
  useEffect(() => {
    let current = true;
    loadDevice(app.tasks, org, device, OVERVIEW_LIMIT).then(
      (found) => {
        if (!current) return;
        setRead(found);
        setCode(null);
      },
      (error: unknown) => current && onFailed(error),
    );
    return () => {
      current = false;
    };
  }, [app, org, device, turn, onFailed]);
  const entities = useMemo(() => (read === null ? null : withSessions(read, sessions)), [read, sessions]);
  useEffect(() => showEntities(app.store, org, entities), [app, org, entities]);
  useEffect(() => () => showEntities(app.store, org, null), [app, org]);
  const shown = useStore((state) => state.monitoring.shown, app.store);
  const data = useTreeData(org, shown?.org === org ? shown.entities : null);
  const { input } = data;
  const openVms = useMemo(
    () =>
      input === null
        ? NO_VMS
        : input.tree.devices
            .flatMap((node) => node.vms.map((found) => found.vm.vm_id))
            .filter((vm) => input.opened.has(sessionsKey(vm))),
    [input],
  );
  return { ...data, openVms, turn, code, onSessions, onFailed };
}

/** Reads the first sessions of an opened VM, again with every `turn` of the detail. */
export function useVmSessions(org: string, vm: string, data: DeviceDetailData): void {
  const { app } = useAppEnv();
  const { turn, onSessions, onFailed } = data;
  useEffect(() => {
    let current = true;
    loadVmSessions(app.tasks, org, vm, OVERVIEW_LIMIT).then(
      (found) => current && onSessions(vm, found),
      (error: unknown) => current && onFailed(error),
    );
    return () => {
      current = false;
    };
  }, [app, org, vm, turn, onSessions, onFailed]);
}
