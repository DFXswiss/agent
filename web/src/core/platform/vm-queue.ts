// The kinds and reasons of the VM start queue of a device (VM-QUEUE, 08-monitoring.md section 4.2), as the hub names them
// in the platform fleet (`fleet.ts`): the kinds of a waiting VM start, and why the device's admission refused it last.
// The reasons are the admission's own list.
export const QUEUE_KINDS = ['work', 'session', 'ci'] as const;
export type QueueKind = (typeof QUEUE_KINDS)[number];
export const QUEUE_REASONS = ['cpu', 'memory', 'disk', 'macos', 'turn'] as const;
export type QueueReason = (typeof QUEUE_REASONS)[number];
