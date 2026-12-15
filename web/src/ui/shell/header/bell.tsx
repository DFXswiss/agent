// The notification bell (06-web.md section 6.2): a link to the center with the unread badge (the hub's count:
// `unread_notifications` of `GET /v1/me`, then the `unread` of live `notification` frames and of read answers; the
// installed app's badge shows the same count), and the
// toasts of live notifications in a polite live region (06-web.md section 12.3). The toasts themselves
// (`screens/notifications/Toasts.tsx`: their sentences, names and target) load with the first toast, so the first load
// carries only the badge and the empty live region (06-web.md section 12.2).
import { lazy, Suspense, useEffect, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { selectUnread } from '../../../core/store/slices/notifications';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ChunkBoundary } from '../../lazy/ChunkBoundary';
import { appBadge } from '../../push/start';
import { useAppEnv } from '../context';
import { HEADER_ICON_BUTTON, ShellIcon } from '../icons';
import { HeaderNotice } from './joined';

export const TOAST_MS = 6_000;

const Toasts = lazy(() => import('../../screens/notifications/Toasts'));

export function Bell() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const unread = useStore(selectUnread, app.store);
  // the badge of the installed app shows the same count
  useEffect(() => appBadge(unread), [unread]);
  const ids = useStore((state) => state.notifications.toasts, app.store);
  const all = useStore((state) => state.notifications.rows, app.store);
  const toasts = useMemo(() => ids.map((id) => all[id]!), [ids, all]);
  // the unread count of `GET /v1/me` again: `notification` frames may have been lost (KOR-11)
  useLiveReload(app.store, () => void app.loadMe().catch(() => null));
  return (
    <>
      <Link
        to="/notifications"
        className={HEADER_ICON_BUTTON}
        aria-label={unread > 0 ? t('notifications.bell.unread', { count: unread }) : t('notifications.bell')}
        data-testid="bell.link"
      >
        <ShellIcon id="notifications" className="h-6 w-6" />
        {unread > 0 && (
          <span
            className="absolute right-0 top-0 min-w-5 rounded-full bg-red-700 px-1 text-center text-xs text-white"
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
          {/* a toast chunk that cannot be loaded shows no toast instead of failing the page (ChunkBoundary) */}
          {toasts.length > 0 && (
            <ChunkBoundary fallback={null}>
              <Suspense fallback={null}>
                <Toasts rows={toasts} />
              </Suspense>
            </ChunkBoundary>
          )}
        </ul>
      </HeaderNotice>
    </>
  );
}

export const headerItem = { id: 'bell', order: 20, Component: Bell };
