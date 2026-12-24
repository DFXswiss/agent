// The notification bell (06-web.md section 6.2): a link to the center with the unread badge (the hub's count:
// `unread_notifications` of `GET /v1/me`, then the `unread` of live `notification` frames and of read answers; the
// installed app's badge shows the same count), and the
// toasts of live notifications – a polite live region (06-web.md section 12.3), each toast closes by itself after
// `TOAST_MS` (paused while hovered or focused, WCAG 2.2.1) or with its button; a click on the text marks it read and
// navigates like the center.
import '../../../core/i18n/lazy/notifications';
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { dismissToast, type NotificationRow, selectUnread } from '../../../core/store/slices/notifications';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { appBadge } from '../../push/start';
import { useOpen } from '../../screens/notifications/useOpen';
import { NotificationText, useNames } from '../../screens/notifications/text';
import { useAppEnv } from '../context';
import { HEADER_ICON_BUTTON, ShellIcon } from '../icons';
import { HeaderNotice } from '../header/joined';

export const TOAST_MS = 6_000;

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
      className="flex items-center gap-4 rounded bg-gray-900 px-4 py-2 text-white shadow"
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

export function Bell() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const unread = useStore(selectUnread, app.store);
  // the badge of the installed app shows the same count
  useEffect(() => appBadge(unread), [unread]);
  const ids = useStore((state) => state.notifications.toasts, app.store);
  const all = useStore((state) => state.notifications.rows, app.store);
  const toasts = useMemo(() => ids.map((id) => all[id]!), [ids, all]);
  useNames(toasts);
  // the unread count of `GET /v1/me` again: `notification` frames may have been lost (KOR-11)
  useLiveReload(app.store, () => void app.loadMe().catch(() => null));
  return (
    <>
      {/* the design's bell: the 20 px icon with the unread count quiet at its top right (monospace, tertiary); below
          `md` the bottom bar's Notifications takes its place */}
      <Link
        to="/notifications"
        className={`${HEADER_ICON_BUTTON} max-md:hidden`}
        aria-label={unread > 0 ? t('notifications.bell.unread', { count: unread }) : t('notifications.bell')}
        data-testid="bell.link"
      >
        <ShellIcon id="notifications" />
        {unread > 0 && (
          <span
            className="absolute right-0.5 top-1 font-mono text-[11px] leading-4 text-gray-500"
            aria-hidden="true"
            data-testid="bell.badge"
          >
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </Link>
      {/* Toasts use the notice row below the fixed-height action bar. While empty the list adds no row (and no row
          gap) but stays in the tree as the live region. */}
      <HeaderNotice>
        <ul aria-live="polite" className="flex w-full flex-col gap-2 empty:hidden" data-testid="bell.toasts">
          {toasts.map((row) => (
            <Toast key={row.notification_id} row={row} />
          ))}
        </ul>
      </HeaderNotice>
    </>
  );
}

export default Bell;
