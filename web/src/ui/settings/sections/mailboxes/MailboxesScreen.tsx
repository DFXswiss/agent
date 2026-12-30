// Every mailbox of the user, the list page `/settings/connections/mailboxes` below the page "Connections" (06-web.md
// section 8.1): newest change first, read page by page as the list is scrolled, each with the same card and actions as
// in the section "Mailboxes". The order by name is made here, because the hub holds the names only sealed (E-101), and
// is one of the whole list: until its last page is read the cards keep the hub's order, and the page says so. The search
// covers name, purpose and address of the mailboxes read; its text may be an e-mail address, so it never stands in the
// address of the page. A card with an open dialog stays whatever the search and the scrolling say (`held`), so what was
// typed there is not lost.
import '../../../../core/i18n/lazy/mailbox';
import { useMemo } from 'react';
import { SORT_KEY } from '../../../../core/calm/query';
import { FullListPage, type SortDef } from '../../../calm/FullListPage';
import { asGiven, byText, useWholeList } from '../../../calm/orders';
import { useQueryParam } from '../../../calm/useQuery';
import { useI18n } from '../../../i18n';
import { LoadFailed } from './LoadFailed';
import { MailboxCard, type MailboxRow, mailboxRowKey } from './MailboxCard';
import { useMailboxes } from './useMailboxes';

/** The mailboxes of one page: each is opened with a request of its own. */
const PAGE = 25;

const textOf = ({ mailbox }: MailboxRow): string =>
  [mailbox.name, mailbox.purpose, mailbox.email].filter((part) => part !== null).join(' ');

/** The order by name in the address. */
const NAME = 'name';
/** A mailbox that does not open has no name to order by: it stands last. */
const nameOf = ({ mailbox }: MailboxRow): string => mailbox.name ?? '';

export function MailboxesScreen() {
  const { t, locale } = useI18n();
  const { list, items, reload, held } = useMailboxes(PAGE);
  const { hasMore } = list.paging;
  const named = useQueryParam(SORT_KEY)[0] === NAME;
  /** The order by name waits for the rest of the list. */
  const unread = hasMore && named;
  const sorts = useMemo(
    (): readonly SortDef<MailboxRow>[] => [
      { id: 'changed', label: t('mailbox.sort.changed'), compare: asGiven },
      { id: NAME, label: t('calm.list.sort.name'), compare: hasMore ? asGiven : byText(nameOf, locale) },
    ],
    [t, locale, hasMore],
  );
  useWholeList(sorts, list.paging);
  return (
    <FullListPage<MailboxRow>
      listId="settings.mailboxes"
      title={t('mailboxes.title')}
      back={{ to: '/settings/connections', label: t('shell.page.connections') }}
      {...((list.code !== null || unread) && {
        intro: (
          <>
            {/* a failed read does not make the list whole: why the order does not apply stays said */}
            {unread && (
              <p role="status" className="text-sm text-gray-600" data-testid="mailboxes.all.reading">
                {t('mailbox.sort.reading')}
              </p>
            )}
            {list.code !== null && <LoadFailed code={list.code} onRetry={reload} />}
          </>
        ),
      })}
      sorts={sorts}
      items={items}
      getKey={mailboxRowKey}
      Row={MailboxCard}
      text={textOf}
      localSearch
      held={held}
      ready={list.rows !== null}
      empty={
        list.rows === null ? (
          list.code === null && <p data-testid="mailboxes.loading">{t('mailbox.loading')}</p>
        ) : (
          <p data-testid="mailboxes.empty">{t('mailbox.empty')}</p>
        )
      }
      hasMore={hasMore}
      loading={list.paging.loading}
      failed={list.paging.failed}
      onLoadMore={list.paging.loadMore}
      testId="mailboxes.all"
    />
  );
}
