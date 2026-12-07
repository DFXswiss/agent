// Audit rows `task.moved` for the tests of the move note (ADR-631 section 9).
import type { AuditRow } from '../../../src/core/monitoring/audit';
import { MOVE_ACTION } from '../../../src/core/sessions/moves';
import { SESSION, TASK } from '../credentials/switch-rows';

export const FROM = '0190f000-0000-7000-8000-0000000000d1';
export const TO = '0190f000-0000-7000-8000-0000000000d2';

export function moveRow(
  seq: number,
  detail: Record<string, unknown> = {},
  action = MOVE_ACTION,
  session: string = SESSION,
): AuditRow {
  return {
    seq,
    at: '2026-12-04T16:30:00.000Z',
    actor_id: null,
    actor_kind: 'hub',
    action,
    result: 'ok',
    org_id: null,
    wg_id: null,
    task_id: TASK,
    session_id: session,
    device_id: TO,
    target_kind: null,
    target_id: null,
    detail: { from_device: FROM, to_device: TO, reason: 'device_short', cut: false, ...detail } as AuditRow['detail'],
    event_id: null,
  };
}
