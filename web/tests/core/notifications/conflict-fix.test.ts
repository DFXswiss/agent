// The notification `pr.conflict_unfixable` (ADR-1088 section 8): the hub could not order the fix of a merge conflict;
// the sentence names the task and the hub's reason (detail `{order_id, pull_id, reason}`), in both languages, and
// falls back to the sentence without a reason when the hub sent none the client knows - the step itself stands on the
// pull request's row.
import { describe, expect, it } from 'vitest';
import de from '../../../src/core/i18n/catalog/notifications.de.json';
import en from '../../../src/core/i18n/catalog/notifications.en.json';
import { CONFLICT_UNFIXABLE_KIND, notificationMessage, notificationTarget } from '../../../src/core/notifications/text';
import { AUTO_FIX_REASONS } from '../../../src/core/pulls/autoFix';
import {
  isNotificationRow,
  NOTIFICATION_KINDS,
  type NotificationRow,
} from '../../../src/core/store/slices/notifications';

const O = '01930001-0000-7000-8000-000000000001';
const W = '01930002-0000-7000-8000-000000000002';
const T = '01930003-0000-7000-8000-000000000003';
const NAMES = { org: 'Acme', wg: 'Research', task: 'Fix', subject: 'Bob', agent: 'Claude' };

const row = (detail: NotificationRow['detail']): NotificationRow => ({
  notification_id: '01930050-0000-7000-8000-000000000050',
  kind: CONFLICT_UNFIXABLE_KIND,
  org_id: O,
  wg_id: W,
  task_id: T,
  ref: null,
  detail,
  target: { kind: 'task', org: O, task: T },
  created_at: '2026-12-14T10:00:00.000Z',
  read_at: null,
});

describe('the notification pr.conflict_unfixable', () => {
  it('is a kind of the client and a valid row', () => {
    expect(NOTIFICATION_KINDS).toContain('pr.conflict_unfixable');
    expect(isNotificationRow(row({ order_id: O, pull_id: W, reason: 'fork_unwritable' }))).toBe(true);
  });

  it('names the task and the hub’s reason, and leads to the task', () => {
    for (const reason of AUTO_FIX_REASONS) {
      expect(notificationMessage(row({ order_id: O, pull_id: W, reason }), NAMES, NAMES)).toEqual({
        key: 'notifications.text.pr.conflict_unfixable.reason',
        params: { task: 'Fix', org: 'Acme' },
        reason: `notifications.conflict-fix.${reason}`,
      });
    }
    expect(notificationTarget(row({ reason: 'no_task' }))).toBe(`/o/${O}/t/${T}`);
  });

  it('says it without a reason when the hub sent none the client knows', () => {
    for (const detail of [null, {}, { reason: 'because' }, { reason: 5 }]) {
      expect(notificationMessage(row(detail), NAMES, NAMES), JSON.stringify(detail)).toEqual({
        key: 'notifications.text.pr.conflict_unfixable',
        params: { task: 'Fix', org: 'Acme' },
      });
    }
  });

  it('has its sentences and every reason in both languages', () => {
    for (const catalog of [en, de] as Record<string, string>[]) {
      expect(catalog['text.pr.conflict_unfixable']).toContain('{task}');
      expect(catalog['text.pr.conflict_unfixable.reason']).toContain('{reason}');
      for (const reason of AUTO_FIX_REASONS) expect(catalog[`conflict-fix.${reason}`], reason).toBeTruthy();
    }
    expect(de['text.pr.conflict_unfixable']).toContain('Task');
    expect(de['text.pr.conflict_unfixable']).not.toContain('Aufgabe');
    expect(Object.keys(de).sort()).toEqual(Object.keys(en).sort());
  });
});
