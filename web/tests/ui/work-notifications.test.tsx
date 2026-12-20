// U-WEB-work-notifications (ADR-906 section 9; WM-17): the names of a notification of the hub's registry - the person
// who made the change from the verified profiles, the sprint by its sealed name, never an ID - and the sentence with
// the changed fields in the reader's words, joined as a list of the language.
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { notificationNames } from '../../src/core/notifications/text';
import type { NotificationRow } from '../../src/core/store/slices/notifications';
import { I18nProvider } from '../../src/ui/i18n';
import { NotificationMessage } from '../../src/ui/screens/notifications/text';
import { putSealed, sealed } from '../core/work/fixtures';
import { named, stored, TASK } from './task-page/kit';
import { workWorld } from './work/world';

afterEach(cleanup);

const SPRINT = '0190f000-0000-7000-8000-0000000000c1';

function row(t: { org: string; wg: string }, kind: string, detail: Record<string, unknown> | null): NotificationRow {
  return {
    notification_id: `n-${kind}`,
    kind,
    org_id: t.org,
    wg_id: t.wg,
    task_id: TASK,
    ref: null,
    detail,
    target: { kind: 'task', org: t.org, task: TASK },
    created_at: '2026-12-19T10:00:00.000Z',
    read_at: null,
  };
}

describe('the names of a notification of work management', () => {
  it('names the acting person and the sprint from what the reader opened, and nothing it did not', async () => {
    const t = await workWorld();
    named(t);
    stored(t);
    const state = () => t.store.getState();
    expect(notificationNames(state(), row(t, 'task.changed', { by: t.me.id, fields: ['urgency'] })).by).toBe(
      'Ada Lovelace',
    );
    expect(notificationNames(state(), row(t, 'task.changed', { by: null, fields: ['urgency'] })).by).toBeUndefined();
    expect(
      notificationNames(state(), row(t, 'task.changed', { by: '0190f000-0000-7000-8000-0000000000d9', fields: [] })).by,
    ).toBeNull();
    const sprintRow = row(t, 'sprint.state', { by: null, state: 'started', sprint_id: SPRINT });
    expect(notificationNames(state(), sprintRow).sprint).toBeNull();
    putSealed(t.store, t.org, [sealed(t.org, 500, 'sprint.profile', SPRINT, { name: 'Sprint 7', goal: 'Ship' })]);
    expect(notificationNames(state(), sprintRow).sprint).toBe('Sprint 7');
    putSealed(t.store, t.org, [sealed(t.org, 501, 'sprint.profile', SPRINT, { goal: 'no name' })]);
    expect(notificationNames(state(), sprintRow).sprint).toBeNull();
    expect(notificationNames(state(), { ...sprintRow, detail: { state: 'started' } }).sprint).toBeNull();
    expect(
      notificationNames(state(), { ...sprintRow, org_id: '0190f000-0000-7000-8000-0000000000e1' }).sprint,
    ).toBeNull();
  });

  it('says the changed fields in the reader words, joined as a list of the language', async () => {
    const t = await workWorld();
    named(t);
    stored(t);
    const changed = row(t, 'task.changed', { by: t.me.id, fields: ['urgency', 'topic_id', 'worklogs'] });
    const names = notificationNames(t.store.getState(), changed);
    const shown = (locale: 'en' | 'de') =>
      render(
        <I18nProvider value={createI18n(locale)}>
          <NotificationMessage row={changed} names={{ ...names, task: '#9 Fix the login' }} />
        </I18nProvider>,
      );
    shown('en');
    expect(screen.getByTestId('notifications.text')).toHaveTextContent(
      'Ada Lovelace changed task “#9 Fix the login”: urgency, topic, and logged time',
    );
    cleanup();
    shown('de');
    expect(screen.getByTestId('notifications.text')).toHaveTextContent(
      'Ada Lovelace hat Task „#9 Fix the login“ geändert: Dringlichkeit, Thema und erfasste Zeit',
    );
  });
});
