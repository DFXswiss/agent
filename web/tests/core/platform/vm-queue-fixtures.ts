// Placeholder data of a device's VM start queue (VM-QUEUE): IDs only, no names.
export const TASK_A = '01930000-0000-7000-8000-0000000000a1';
export const TASK_B = '01930000-0000-7000-8000-0000000000b2';
export const QUEUE_NOW = Date.parse('2026-12-02T12:00:00.000Z');

export function queueFixture(change: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    ts: '2026-12-02T11:59:50.000Z',
    stale: false,
    stale_at: '2026-12-02T12:00:50.000Z',
    counts: { work: 2, session: 1, ci: 0 },
    entries: [
      {
        kind: 'work',
        task_id: TASK_A,
        memory_mib: 16384,
        cpus: 8,
        since: '2026-12-02T11:50:00.000Z',
        reason: 'memory',
        hold: false,
      },
      {
        kind: 'session',
        task_id: TASK_B,
        memory_mib: 8192,
        cpus: 4,
        since: '2026-12-02T11:55:00.000Z',
        reason: 'cpu',
        hold: true,
      },
      {
        kind: 'work',
        task_id: null,
        memory_mib: 8192,
        cpus: null,
        since: '2026-12-02T11:58:00.000Z',
        reason: null,
        hold: false,
      },
    ],
    ...change,
  };
}
