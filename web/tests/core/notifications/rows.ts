// A notification row for the tests (`notification_row` of the API); the last character of the ID gives the second.
// By default an org-level whiteboard entry with the hub's detail and target of one.
import type { NotificationRow } from '../../../src/core/store/slices/notifications';

const ORG = '0190f000-0000-7000-8000-00000000000a';
const ENTRY = '0190f000-0000-7000-8000-0000000000e1';

export const notification = (id: string, overrides: Partial<NotificationRow> = {}): NotificationRow => ({
  notification_id: id,
  kind: 'whiteboard.entry',
  org_id: ORG,
  wg_id: null,
  task_id: null,
  ref: ENTRY,
  detail: { entry: ENTRY },
  target: { kind: 'board', level: 'org', org: ORG },
  created_at: `2026-11-21T12:00:0${id.slice(-1)}.000Z`,
  read_at: null,
  ...overrides,
});
