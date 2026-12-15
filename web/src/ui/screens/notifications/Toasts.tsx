// The bell's toasts (06-web.md section 6.2), loaded with the first toast, out of the first load (section 12.2). Each
// closes after `TOAST_MS` (paused while hovered or focused, WCAG 2.2.1) or with its button; a click opens its target.
import { useEffect, useState } from 'react';
import { dismissToast, type NotificationRow } from '../../../core/store/slices/notifications';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { TOAST_MS } from '../../shell/header/bell';
import { NotificationText, useNames } from './text';
import { useOpen } from './useOpen';

function Toast({ row }: { readonly row: NotificationRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const open = useOpen();
  const [paused, setPaused] = useState(false);
  useEffect(() => {
    if (paused) return;
    const timer = setTimeout(() => dismissToast(app.store, row.notification_id), TOAST_MS);
    return () => clearTimeout(timer);
  }, [app, row.notification_id, paused]);
  return (
    <li
      className="flex items-center gap-3 rounded bg-gray-900 px-4 py-2 text-white shadow"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
      data-testid="bell.toast"
      data-paused={paused}
    >
      <button
        type="button"
        className="min-h-11 text-left underline-offset-2 hover:underline"
        onClick={() => {
          dismissToast(app.store, row.notification_id);
          void open(row);
        }}
        data-testid="bell.toast.open"
      >
        <NotificationText row={row} />
      </button>
      <button
        type="button"
        className="min-h-11 min-w-11"
        onClick={() => dismissToast(app.store, row.notification_id)}
        aria-label={t('notifications.toast.close')}
        data-testid="bell.toast.close"
      >
        ×
      </button>
    </li>
  );
}

/** The items of the bell's live region `bell.toasts`, one per open toast. */
export default function Toasts({ rows }: { readonly rows: readonly NotificationRow[] }) {
  useNames(rows);
  return (
    <>
      {rows.map((row) => (
        <Toast key={row.notification_id} row={row} />
      ))}
    </>
  );
}
