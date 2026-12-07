// The VM start queue of a device (VM-QUEUE, 08-monitoring.md section 4.2): what the hub kept of
// the device's newest report (`agent_hub.monitoring.vm_queue`) - the waiting VM starts per kind and the oldest of them
// with task, requested size, since when and the reason of the last refusal by the device's admission. A device without
// a report has no queue (`null`): "not available", never an empty queue. The reasons are the admission's own list.
import { isRecord } from '../registry';

export const QUEUE_KINDS = ['work', 'session', 'ci'] as const;
export type QueueKind = (typeof QUEUE_KINDS)[number];
export const QUEUE_REASONS = ['cpu', 'memory', 'disk', 'macos', 'turn'] as const;
export type QueueReason = (typeof QUEUE_REASONS)[number];

export interface QueueEntry {
  readonly kind: QueueKind;
  /** The task the VM is for; null when none or not known (a login VM). */
  readonly task_id: string | null;
  readonly memory_mib: number;
  readonly cpus: number | null;
  /** Since when it waits (ISO time of the device). */
  readonly since: string;
  /** The reason of its last refusal; null before the first look and while nothing the admission judges holds it. */
  readonly reason: QueueReason | null;
  /** A session the device refused: the hub places its next attempt, here or on another device. */
  readonly hold: boolean;
}

export interface DeviceQueue {
  /** The time of the sample that reported the queue. */
  readonly ts: string;
  readonly stale: boolean;
  /** When the report turns stale (the hub's, 60 s after `ts`). */
  readonly stale_at: string;
  readonly counts: Readonly<Record<QueueKind, number>>;
  readonly entries: readonly QueueEntry[];
}

export interface QueueGroup {
  readonly kind: QueueKind;
  /** Every waiting start of the kind (the hub's count, also beyond the listed entries). */
  readonly waiting: number;
  /** The listed entries of the kind, newest first. */
  readonly entries: readonly QueueEntry[];
  /** The earliest and the latest entry time of the listed entries (epoch ms), null without any. */
  readonly from: number | null;
  readonly to: number | null;
  /** How long the oldest listed entry waits at `now` (seconds), null without any. */
  readonly longestS: number | null;
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const isTime = (value: unknown): value is string => typeof value === 'string' && !Number.isNaN(Date.parse(value));

function parseEntry(value: unknown): QueueEntry | null {
  if (!isRecord(value)) return null;
  const { kind, task_id: task, memory_mib: memory, cpus, since, reason, hold } = value;
  if (!(QUEUE_KINDS as readonly unknown[]).includes(kind) || typeof hold !== 'boolean') return null;
  if (task !== null && typeof task !== 'string') return null;
  if (!isCount(memory) || !isTime(since)) return null;
  if (cpus !== null && !(isCount(cpus) && cpus > 0)) return null;
  if (reason !== null && !(QUEUE_REASONS as readonly unknown[]).includes(reason)) return null;
  return {
    kind: kind as QueueKind,
    task_id: task,
    memory_mib: memory,
    cpus,
    since,
    reason: reason as QueueReason | null,
    hold,
  };
}

/** The queue of the hub's answer for one device; null when absent or not of the known shape ("not available"). */
export function parseQueue(value: unknown): DeviceQueue | null {
  if (!isRecord(value) || !isTime(value.ts) || typeof value.stale !== 'boolean' || !isTime(value.stale_at)) return null;
  const { counts, entries } = value;
  if (!isRecord(counts) || !Array.isArray(entries)) return null;
  if (!QUEUE_KINDS.every((kind) => isCount(counts[kind]))) return null;
  const parsed = entries.map(parseEntry);
  if (parsed.some((entry) => entry === null)) return null;
  return {
    ts: value.ts,
    stale: value.stale,
    stale_at: value.stale_at,
    counts: { work: counts.work as number, session: counts.session as number, ci: counts.ci as number },
    entries: parsed as QueueEntry[],
  };
}

/** One group per kind that has a waiting start, in the order of `QUEUE_KINDS`; entries newest first. */
export function queueGroups(queue: DeviceQueue, now: number): QueueGroup[] {
  const groups: QueueGroup[] = [];
  for (const kind of QUEUE_KINDS) {
    const waiting = queue.counts[kind];
    if (waiting === 0) continue;
    const entries = queue.entries
      .filter((entry) => entry.kind === kind)
      .sort((a, b) => Date.parse(b.since) - Date.parse(a.since));
    const times = entries.map((entry) => Date.parse(entry.since));
    const from = times.length === 0 ? null : Math.min(...times);
    const to = times.length === 0 ? null : Math.max(...times);
    groups.push({
      kind,
      waiting,
      entries,
      from,
      to,
      longestS: from === null ? null : Math.max(0, (now - from) / 1000),
    });
  }
  return groups;
}
