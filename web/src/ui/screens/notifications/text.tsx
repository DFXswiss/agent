// The sentence of a notification for the center and the toasts: kind + decrypted names (`core/notifications/text.ts`),
// neutral fallbacks while a name is not read yet; the names are pulled once per row set. The center reads the names
// of all its rows with one selector (`namesSelector`), a toast with its own (`NotificationText`). A model switch
// names its access kinds and the release time in the user's zone (ADR-081 section 5), and a notice that no subscription
// of the organization is usable names its release the same way.
import '../../../core/i18n/lazy/notifications';
import { useEffect } from 'react';
import { formatClock, localTimeZone } from '../../../core/i18n';
import { pullNames } from '../../../core/notifications/actions';
import { type Names, notificationMessage, notificationNames } from '../../../core/notifications/text';
import type { Selector } from '../../../core/store';
import type { NotificationRow } from '../../../core/store/slices/notifications';
import { useNow } from '../../countdown/useNow';
import { cachedSelector } from '../../hooks/cachedSelector';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useWorkTasksOf } from '../../work/hooks';

/** Pulls the names `rows` refer to (profiles, device labels, task titles, and the key prefixes of work management). */
export function useNames(rows: readonly NotificationRow[]): void {
  const { app } = useAppEnv();
  useEffect(() => {
    if (rows.length > 0) void pullNames(app.tasks, rows);
  }, [app, rows]);
  // a notification names its task by its key while work management is on (ADR-906 section 2; WM-06): the names and
  // the rows of its tasks, also of a task no list has loaded
  useWorkTasksOf(
    rows.flatMap((row) =>
      row.task_id !== null && row.org_id !== null ? [{ org: row.org_id, task: row.task_id }] : [],
    ),
  );
}

/** Notification ID → the names of its text for every row; recomputed only when the `events`, `agents` or `support`
 *  slice, the task rows, the hub's configuration (the switch) or the organizations' logs changed. */
export function namesSelector(rows: readonly NotificationRow[]): Selector<ReadonlyMap<string, Names>> {
  return cachedSelector(
    (state) => [state.events, state.agents, state.support, state.tasks.tasks, state.config, state.orgs],
    (state) => new Map(rows.map((row) => [row.notification_id, notificationNames(state, row)])),
  );
}

/** The text of one toast (its own selector: at most `MAX_TOASTS` are open). */
export function NotificationText({ row }: { readonly row: NotificationRow }) {
  const { app } = useAppEnv();
  const names = useStore((state) => notificationNames(state, row), app.store);
  return <NotificationMessage row={row} names={names} />;
}

/** The text of a notification with the names the list read for it. */
export function NotificationMessage({ row, names }: { readonly row: NotificationRow; readonly names: Names }) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const fallback = {
    org: t('notifications.unnamed.org'),
    wg: t('notifications.unnamed.wg'),
    task: t('notifications.unnamed.task'),
    subject: t('notifications.unnamed.subject'),
    agent: t('notifications.unnamed.agent'),
  };
  const message = notificationMessage(row, names, fallback);
  let params: Record<string, string> =
    message.reason === undefined ? message.params : { ...message.params, reason: t(message.reason) };
  const switched = message.switched;
  if (switched !== undefined) {
    params = {
      ...params,
      from: t(`notifications.access.${switched.from}`),
      to: t(`notifications.access.${switched.to}`),
      ...(switched.until !== null && {
        time: formatClock(switched.until, { locale, timeZone: localTimeZone(), now }),
      }),
    };
  }
  if (message.until !== undefined) {
    params = { ...params, time: formatClock(message.until, { locale, timeZone: localTimeZone(), now }) };
  }
  if (message.fields !== undefined) {
    // the changed fields of a `task.changed`, each in the reader's words, joined as a list of the language
    const words = message.fields.map((key) => t(key));
    params = { ...params, fields: new Intl.ListFormat(locale, { type: 'conjunction' }).format(words) };
  }
  return <span data-testid="notifications.text">{t(message.key, params)}</span>;
}
