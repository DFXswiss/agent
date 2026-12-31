// The rows of the monitoring tree (06-web.md sections 7.3 and 9.1): a VM, a session, a work VM and the "none" note under
// an open node – below the open card of a device on the page "Devices" and on the subpage of the unassigned entries
// alike (a device itself is the card, `devices/DeviceCard.tsx`, ADR-760). A row renders only what its `TreeRow` carries
// (memoized by `WindowedList` with `sameRow`); the screen gives the org and the toggle through `TreeContext`, the ages
// count in their own cells (`Age`).
import '../../../core/i18n/lazy/calm';
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/vm-memory';
import { createContext, type ReactNode, useContext, useId } from 'react';
import { Link } from 'react-router-dom';
import { costUsd, netRates, type Sampled } from '../../../core/monitoring/overview';
import { vmMemory } from '../../../core/monitoring/memory';
import { useShownState } from '../../hooks/useShownState';
import { useI18n } from '../../i18n';
import { NoName } from '../../names/names';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import { EntityCharts } from './EntityCharts';
import { CpuStateBadge, CpuValues } from './cpu';
import { MemoryBadge, MemoryInside } from './memory';
import { Age, Metric, orNone, Toggle } from './parts';
import {
  type AllRow,
  chartsKey,
  type NoneRow,
  type SessionRow,
  sessionsKey,
  type TreeRow,
  type VmRow,
  type WorkvmRow,
} from './tree';
import { useUnits } from './units';

export interface TreeActions {
  readonly org: string;
  /** Opens or closes a drill-down or chart panel (`tree.ts` keys). */
  readonly flip: (key: string) => void;
}

export const TreeContext = createContext<TreeActions | null>(null);

export const useTree = (): TreeActions => useContext(TreeContext)!;

/** CPU, memory, disk and network of a sample (the shared part of every level), each share the hub's. A VM whose memory
 * inside was measured labels its memory as the host value, an extra next to the memory inside (08-monitoring.md
 * section 1.1). */
function Resources(props: { readonly item: Sampled; readonly prefix: string; readonly diskKey?: string }) {
  const { t } = useI18n();
  const units = useUnits();
  const latest = props.item.latest;
  const memoryKey = vmMemory(latest) === null ? 'monitoring.memory' : 'vm-memory.host';
  const rates = netRates(props.item);
  const pair = (used: number | null, limit: number | null, part: number | null) => {
    const text = `${orNone(used, units.bytes)} / ${orNone(limit, units.bytes)}`;
    return part === null ? text : `${text} (${units.percent(part)})`;
  };
  return (
    <>
      <Metric label={t('monitoring.cpu')} testId={`${props.prefix}.cpu`}>
        {orNone(latest?.cpu_ratio ?? null, units.cores)}
      </Metric>
      <Metric label={t(memoryKey)} testId={`${props.prefix}.memory`}>
        {pair(latest?.mem_used_bytes ?? null, latest?.mem_limit_bytes ?? null, latest?.mem_share ?? null)}
      </Metric>
      <Metric label={t(props.diskKey ?? 'monitoring.disk')} testId={`${props.prefix}.disk`}>
        {pair(latest?.disk_used_bytes ?? null, latest?.disk_limit_bytes ?? null, latest?.disk_share ?? null)}
      </Metric>
      <Metric label={t('monitoring.network')} testId={`${props.prefix}.network`}>
        {rates === null
          ? t('monitoring.network.total', {
              rx: orNone(latest?.net_rx_bytes ?? null, units.bytes),
              tx: orNone(latest?.net_tx_bytes ?? null, units.bytes),
            })
          : t('monitoring.network.rate', { rx: units.rate(rates.rx), tx: units.rate(rates.tx) })}
      </Metric>
    </>
  );
}

function Header(props: { readonly item: Sampled; readonly prefix: string; readonly children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      {props.children}
      <Age item={props.item} testId={`${props.prefix}.age`} />
    </div>
  );
}

type ChartsKind = 'device' | 'vm' | 'session' | 'workvm';

/** The button "Charts" of an entity, controlling the panel `panel`. */
interface ChartsProps {
  readonly kind: ChartsKind;
  readonly id: string;
  readonly open: boolean;
  readonly panel: string;
}

function ChartsToggle(props: ChartsProps) {
  const { t } = useI18n();
  const { flip } = useTree();
  return (
    <Toggle
      open={props.open}
      onToggle={() => flip(chartsKey(props.kind, props.id))}
      testId={`monitoring.${props.kind}.charts-toggle`}
      controls={props.panel}
    >
      {t(props.open ? 'monitoring.charts.hide' : 'monitoring.charts.show')}
    </Toggle>
  );
}

/** The panel of an entity's charts, read while open. `min-w-0`: without it the panel, a flex item, is at least as wide
 *  as its widest content (the range switch, `w-max`), and on a phone its charts ran past the right edge of the row
 *  (ADR-3757); with it the range switch wraps and every chart fits. Closed it takes no room (`empty:hidden`). */
function ChartsPanel(props: ChartsProps) {
  return (
    <div id={props.panel} className="w-full min-w-0 basis-full empty:hidden" data-testid="monitoring.charts.panel">
      {props.open && <EntityCharts kind={props.kind} id={props.id} />}
    </div>
  );
}

/** The button "Charts" of an entity and its panel (the full width of the row below the buttons), for the card of a
 *  device (`DeviceCard.tsx`), whose own inset is the content area's edge (ADR-3757 point 3). */
export function Charts(props: { readonly kind: ChartsKind; readonly id: string; readonly open: boolean }) {
  const panel = useId();
  return (
    <>
      <ChartsToggle {...props} panel={panel} />
      <ChartsPanel {...props} panel={panel} />
    </>
  );
}

/** The reachability of a sampled entity; `onlyUnreachable` (a device card, where presence already says the device is
 *  there) shows it only while the entity is not reachable, greyed while its sample is `stale` (the card's other values
 *  of the sample are greyed the same way; a tree row greys as a whole). */
export function Reachable(props: {
  readonly sample: Sampled;
  readonly prefix: string;
  readonly onlyUnreachable?: boolean;
  readonly stale?: boolean;
}) {
  const { t } = useI18n();
  const reachable = props.sample.latest?.reachable ?? null;
  if (reachable === null || (reachable && props.onlyUnreachable === true)) return null;
  return (
    <span
      className={props.stale === true ? 'text-sm text-gray-600' : 'text-sm'}
      data-testid={`${props.prefix}.reachable`}
      data-reachable={String(reachable)}
    >
      {t(reachable ? 'monitoring.reachable' : 'monitoring.unreachable')}
    </span>
  );
}

/** The head of a tree row: its header line, its figures and its buttons, indented by its level and marked by the left
 *  border of its kind. The row's charts stand below the head in the full width of the row, never inside this
 *  indentation (ADR-3757 point 6.8: no horizontal margin or padding between a chart and its content area). */
function Head(props: { readonly level: number; readonly tone: string; readonly children: ReactNode }) {
  return (
    <div
      className={`flex min-w-0 flex-col gap-2 border-l-2 pl-4 ${props.tone} ${INDENT[props.level]!}`}
      data-testid="monitoring.row.head"
      data-level={props.level}
    >
      {props.children}
    </div>
  );
}

function SessionView({ row }: { readonly row: SessionRow }) {
  const { t } = useI18n();
  const { org } = useTree();
  const units = useUnits();
  const panel = useId();
  const { item } = row;
  const usage = item.usage;
  const shown = useShownState(item.session_id, item.state, item.task_id);
  const charts = { kind: 'session', id: item.session_id, open: row.charts, panel } as const;
  return (
    <>
      <Head level={row.level} tone="border-gray-200">
        <Header item={item} prefix="monitoring.session">
          <Link
            className="inline-flex min-h-11 items-center font-medium underline"
            to={`/o/${encodeURIComponent(org)}/t/${encodeURIComponent(item.task_id)}`}
            data-testid="monitoring.session.task"
          >
            {row.title ?? <NoName t={t} text={t('names.task.unknown')} id={item.task_id} />}
          </Link>
          <span
            className="rounded bg-gray-100 px-2 text-sm"
            data-testid="monitoring.session.state"
            data-state={shown}
          >
            {t(`task.state.${shown}`)}
          </span>
        </Header>
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Resources item={item} prefix="monitoring.session" diskKey="monitoring.workspace" />
          <Metric label={t('monitoring.tokens')} testId="monitoring.session.tokens">
            {usage === null
              ? '–'
              : t('monitoring.tokens.value', {
                  input: units.number(usage.input_tokens),
                  output: units.number(usage.output_tokens),
                })}
          </Metric>
          <Metric label={t('monitoring.cost')} testId="monitoring.session.cost">
            {usage === null ? '–' : units.money(costUsd(usage))}
          </Metric>
          <Metric label={t('monitoring.context')} testId="monitoring.session.context">
            {orNone(item.context_share, units.percent)}
          </Metric>
        </dl>
        <div className="flex flex-wrap gap-2">
          <ChartsToggle {...charts} />
        </div>
        {row.workvms > 0 && (
          <p className="text-sm text-gray-700" data-testid="monitoring.session.workvms">
            {t('monitoring.workvms', { count: row.workvms })}
          </p>
        )}
      </Head>
      <ChartsPanel {...charts} />
    </>
  );
}

/** A work VM of a session (KOR-29): its own resources and runtime, no workgroup VM involved. */
function WorkvmView({ row }: { readonly row: WorkvmRow }) {
  const { t } = useI18n();
  const units = useUnits();
  const panel = useId();
  const { item } = row;
  const charts = { kind: 'workvm', id: item.workvm_id, open: row.charts, panel } as const;
  return (
    <>
      <Head level={row.level} tone="border-amber-200">
        <Header item={item} prefix="monitoring.workvm">
          <span className="font-medium" data-testid="monitoring.workvm.name">
            <NoName t={t} text={t('monitoring.workvm')} id={item.workvm_id} showId />
          </span>
          <span
            className="rounded bg-gray-100 px-2 text-sm"
            data-testid="monitoring.workvm.state"
            data-state={item.state}
          >
            {item.state}
          </span>
          <MemoryBadge sample={item.latest} prefix="monitoring.workvm" />
          <CpuStateBadge state={row.stale ? null : item.cpu_state} prefix="monitoring.workvm" />
        </Header>
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Resources item={item} prefix="monitoring.workvm" />
          <CpuValues item={item} prefix="monitoring.workvm" busy />
          <Metric label={t('monitoring.uptime')} testId="monitoring.workvm.uptime">
            {orNone(item.latest?.uptime_seconds ?? null, units.duration)}
          </Metric>
          <MemoryInside sample={item.latest} prefix="monitoring.workvm.memory" />
        </dl>
        <div className="flex flex-wrap gap-2">
          <ChartsToggle {...charts} />
        </div>
      </Head>
      <ChartsPanel {...charts} />
    </>
  );
}

function VmView({ row }: { readonly row: VmRow }) {
  const { t } = useI18n();
  const { flip } = useTree();
  const units = useUnits();
  const panel = useId();
  const vm = row.item;
  const charts = { kind: 'vm', id: vm.vm_id, open: row.charts, panel } as const;
  return (
    <>
      <Head level={row.level} tone="border-blue-200">
        <Header item={vm} prefix="monitoring.vm">
          <span className="font-medium" data-testid="monitoring.vm.name">
            {vm.vm_id}
          </span>
          {vm.wg_id !== null && (
            <span className="text-sm text-gray-700" data-testid="monitoring.vm.wg">
              {row.wgName ?? t('monitoring.wg.unnamed')}
            </span>
          )}
          <span className="rounded bg-gray-100 px-2 text-sm" data-testid="monitoring.vm.state" data-state={vm.state}>
            {t(`monitoring.vm-state.${vm.state}`)}
          </span>
          <Reachable sample={vm} prefix="monitoring.vm" />
          <MemoryBadge sample={vm.latest} prefix="monitoring.vm" />
          <CpuStateBadge state={row.stale ? null : vm.cpu_state} prefix="monitoring.vm" />
        </Header>
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4">
          <Resources item={vm} prefix="monitoring.vm" />
          <CpuValues item={vm} prefix="monitoring.vm" busy={false} />
          <Metric label={t('monitoring.uptime')} testId="monitoring.vm.uptime">
            {orNone(vm.latest?.uptime_seconds ?? null, units.duration)}
          </Metric>
          <MemoryInside sample={vm.latest} prefix="monitoring.vm.memory" />
        </dl>
        <div className="flex flex-wrap gap-2">
          <Toggle open={row.open} onToggle={() => flip(sessionsKey(vm.vm_id))} testId="monitoring.vm.sessions-toggle">
            {t('monitoring.sessions', { count: row.count })}
          </Toggle>
          <ChartsToggle {...charts} />
        </div>
      </Head>
      <ChartsPanel {...charts} />
    </>
  );
}

function NoneView({ row }: { readonly row: NoneRow }) {
  const { t } = useI18n();
  return <>{t(row.of === 'device' ? 'monitoring.vms.none' : 'monitoring.sessions.none')}</>;
}

/** The link below the first entries of an opened level to the list page of all of them (`tree.ts`, `Cut`). */
function AllView({ row }: { readonly row: AllRow }) {
  const { t } = useI18n();
  const units = useUnits();
  return (
    <Link
      className="inline-flex min-h-11 items-center text-sm text-blue-800 underline"
      to={row.to}
      data-testid="monitoring.all.link"
      data-total={row.total}
    >
      {t('calm.overview.show-all', { count: units.number(row.total) })}
    </Link>
  );
}

/** One row of the tree (the `Row` of `WindowedList`). */
export function TreeRowView({ item: row }: RowProps<TreeRow>) {
  switch (row.kind) {
    case 'vm':
      return <VmView row={row} />;
    case 'session':
      return <SessionView row={row} />;
    case 'workvm':
      return <WorkvmView row={row} />;
    case 'none':
      return <NoneView row={row} />;
    case 'all':
      return <AllView row={row} />;
  }
}

/** Indentation per level (static classes: Tailwind compiles them from the source): on the head of a row (`Head`) and on
 *  a note, never around a row's charts. */
const INDENT = ['', 'ml-4 sm:ml-8', 'ml-8 sm:ml-16', 'ml-12 sm:ml-24'] as const;

const greyed = (stale: boolean): string => (stale ? 'text-gray-600' : '');

/** The `<li>` of a row: its classes and the test hooks of the former nested lists. A row with charts has no
 *  horizontal margin or padding of its own: its head carries the level (`Head`), its charts the row's full width. */
const ROW = 'flex min-w-0 flex-col gap-2 py-2';

export function treeRowAttributes(row: TreeRow): RowAttributes {
  const indent = INDENT[row.level]!;
  switch (row.kind) {
    case 'vm':
      return {
        className: `${ROW} ${greyed(row.stale)}`,
        'data-testid': 'monitoring.vm',
        'data-vm': row.item.vm_id,
        'data-stale': String(row.stale),
      };
    case 'session':
      return {
        className: `${ROW} ${greyed(row.stale)}`,
        'data-testid': 'monitoring.session',
        'data-session': row.item.session_id,
        'data-stale': String(row.stale),
      };
    case 'workvm':
      return {
        className: `${ROW} ${greyed(row.stale)}`,
        'data-testid': 'monitoring.workvm',
        'data-workvm': row.item.workvm_id,
        'data-session': row.item.session_id,
        'data-stale': String(row.stale),
      };
    case 'none':
      return row.of === 'device'
        ? {
            className: `text-sm text-gray-600 ${indent}`,
            'data-testid': 'monitoring.device.no-vms',
            'data-device': row.id,
          }
        : {
            className: `text-sm text-gray-600 ${indent}`,
            'data-testid': 'monitoring.vm.no-sessions',
            'data-vm': row.id,
          };
    case 'all':
      return { className: indent, 'data-testid': 'monitoring.all' };
  }
}
