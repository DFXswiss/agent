// The notification center (06-web.md section 6.2): the user's notifications newest first with client-side, content-free
// texts and the time; unread rows are marked; a click marks the row read and navigates to its target; "Mark all read";
// older rows load as the list is scrolled. New rows of the active org arrive live. The page is a list page
// (`FullListPage`): nothing but its one list stands on it, with "Mark all read" as the action on that list.
//
// Volume (ADR-086 section 1): the rows are a windowed list newest first (`PAGE` more per move or loaded page, at most
// `MAX_ROWS` rendered), memoized on the row and its names; the names of all rows come from one
// selector of the list, never one per row.
import '../../../core/i18n/lazy/notifications';
import { useEffect, useMemo, useState } from 'react';
import { parseTime } from '../../../core/encoding/time';
import { exactTime, relativeTime } from '../../../core/calm/time';
import { localTimeZone } from '../../../core/i18n';
import { loadNotifications, readAll } from '../../../core/notifications/actions';
import { type Names } from '../../../core/notifications/text';
import { type NotificationRow, sortedRows } from '../../../core/store/slices/notifications';
import { sendErrorCode } from '../../../core/tasks/send';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { shallowSame } from '../audit/select';
import { NotificationMessage, namesSelector, useNames } from './text';
import { useOpen } from './useOpen';
import { FullListPage } from '../../calm/FullListPage';
import { BUTTON, COUNT, QUIET } from '../task/look';
import { selectUnread } from '../../../core/store/slices/notifications';
import { formatNumber } from '../../../core/i18n';

/** Rows added by a move or a loaded page, the cap. */
export const PAGE = 50;
export const MAX_ROWS = 200;

function timeOf(row: NotificationRow): number {
  try {
    return parseTime(row.created_at);
  } catch {
    return 0;
  }
}

interface Item {
  readonly row: NotificationRow;
  readonly names: Names;
}

const keyOf = (item: Item): string => item.row.notification_id;

const same = (a: Item, b: Item): boolean => a.row === b.row && shallowSame(a.names, b.names);

function Row({ item }: RowProps<Item>) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const open = useOpen();
  const { row } = item;
  const unread = row.read_at === null;
  const at = timeOf(row);
  return (
    // a row of the design's card table: the text (an unread one in bold, with the word for screen readers), the time
    // in mono at the right; on a phone the time is the second line. It fills its row of the list to the edges
    <button
      type="button"
      className={`-mx-4 -my-2 flex min-h-11 w-[calc(100%+2rem)] min-w-0 flex-col items-start gap-x-4 gap-y-1 px-4 py-3 text-left text-sm hover:bg-gray-50 md:flex-row md:items-center ${unread ? 'font-semibold text-gray-900' : 'text-gray-700'}`}
      onClick={() => void open(row)}
      data-testid="notifications.item"
      data-kind={row.kind}
      data-unread={unread}
    >
      <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
        {unread && <span className="sr-only">{`${t('notifications.unread')}: `}</span>}
        <NotificationMessage row={row} names={item.names} />
      </span>
      {at !== 0 && (
        <time
          className="shrink-0 whitespace-nowrap font-mono text-xs font-normal text-gray-500 md:w-40 md:text-right"
          dateTime={new Date(at).toISOString()}
          title={exactTime(at, { locale, timeZone: localTimeZone() })}
          data-testid="notifications.item.time"
        >
          {relativeTime(at, { locale, timeZone: localTimeZone(), now: app.tasks.now() })}
        </time>
      )}
    </button>
  );
}

export function NotificationsScreen() {
  const { app } = useAppEnv();
  const { t, error, locale } = useI18n();
  const all = useStore((state) => state.notifications.rows, app.store);
  const list = useStore((state) => state.notifications.list, app.store);
  const rows = useMemo(() => sortedRows(all), [all]);
  const names = useStore(
    useMemo(() => namesSelector(rows), [rows]),
    app.store,
  );
  const items = useMemo(
    () => rows.map((row): Item => ({ row, names: names.get(row.notification_id)! })),
    [rows, names],
  );
  const [code, setCode] = useState<string | null>(null);
  useNames(rows);
  useEffect(() => {
    void loadNotifications(app.tasks);
  }, [app]);
  useLiveReload(app.store, () => void loadNotifications(app.tasks));
  const markAll = async () => {
    setCode(null);
    try {
      await readAll(app.tasks);
    } catch (failure) {
      setCode(sendErrorCode(failure));
    }
  };
  const unread = rows.some((row) => row.read_at === null);
  // the hub's unread count, as the bell shows it
  const unreadCount = useStore(selectUnread, app.store);
  return (
    <FullListPage<Item>
      listId="notifications"
      title={t('notifications.title')}
      tools={
        <>
          <span className={COUNT} data-testid="notifications.unread">
            {`${t('notifications.unread')}: ${formatNumber(unreadCount, locale)}`}
          </span>
          {unread && (
            <button
              type="button"
              className={BUTTON}
              onClick={() => void markAll()}
              data-testid="notifications.mark-all"
            >
              {t('notifications.mark-all')}
            </button>
          )}
        </>
      }
      {...((code !== null || list.status === 'error') && {
        intro: (
          <>
            {code !== null && (
              <p role="alert" className="text-sm text-red-800" data-testid="notifications.mark-all.error">
                {error(code).title}
              </p>
            )}
            {list.status === 'error' && (
              <div
                role="alert"
                className="flex items-center gap-2 text-sm text-red-800"
                data-testid="notifications.error"
              >
                <span>{error(list.code!).title}</span>
                <button type="button" className={QUIET} onClick={() => void loadNotifications(app.tasks)}>
                  {t('notifications.reload')}
                </button>
              </div>
            )}
          </>
        ),
      })}
      items={items}
      getKey={keyOf}
      Row={Row}
      same={same}
      page={PAGE}
      maxRows={MAX_ROWS}
      ready={items.length > 0 || list.nextBefore !== null}
      empty={
        list.status === 'ready' && (
          <p className="text-sm text-gray-600" data-testid="notifications.empty">
            {t('notifications.empty')}
          </p>
        )
      }
      tableHead={
        // the head of the card table: the columns Notification and When (from `md`; a phone shows two lines)
        <div
          className="hidden border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 md:flex md:gap-4"
          aria-hidden="true"
          data-testid="notifications.head.columns"
        >
          <span className="flex-1">{t('notifications.col.text')}</span>
          <span className="w-40 text-right">{t('notifications.col.when')}</span>
        </div>
      }
      hasMore={list.nextBefore !== null}
      loading={list.status === 'loading'}
      failed={list.status === 'error'}
      onLoadMore={() => void loadNotifications(app.tasks, true)}
      testId="notifications"
    />
  );
}
