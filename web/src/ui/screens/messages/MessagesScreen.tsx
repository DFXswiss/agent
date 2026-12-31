// The direct messages of an organization (ADR-1050), a calm page (ADR-796) in the DFX Work design's two-pane layout
// (`MessagesFrame`): the landing page `/o/:org/messages` opens the newest conversation (the first of the hub's list) in
// the main pane, as a conversation's own page does with its person; beside it the card "Conversations" with the hub's
// counts (conversations, unread messages), "Show all {n}" to the full list and the control to write to another member
// (the design's People column is a later step). The full list of conversations is
// the sub-page `/o/:org/messages/all`, read page by page from the hub as it is scrolled, with its search by name and
// its order; the one by name waits for the whole list (`useWholeList`), because the hub holds no name. A row is a link
// to the conversation (its name, the hub's unread count, the number of messages and the time of the newest one).
import '../../../core/i18n/lazy/direct';
import '../../../core/i18n/lazy/names';
import { useId, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import type { Conversation } from '../../../core/direct/messages';
import { formatNumber } from '../../../core/i18n';
import { memberRows } from '../../../core/org/members';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { byText, useWholeList } from '../../calm/orders';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { PickerSelect } from '../../lists/PickerSelect';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { LoadError } from '../errors/pages';
import { memberName } from '../members/MemberTable';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type Load, useConversations } from './data';
import { conversationPath, messagesPath } from './paths';
import { PAGE, PageHead } from '../../calm/Page';
import { OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT, LINK, PRIMARY } from '../task/look';
import { ConversationPane } from './ConversationScreen';
import '../../../core/i18n/lazy/calm';

interface Item {
  readonly org: string;
  readonly conversation: Conversation;
  readonly name: string;
}

const keyOf = (item: Item): string => item.conversation.with;

function ConversationRow({ item }: RowProps<Item>) {
  const { t, locale } = useI18n();
  const { conversation } = item;
  return (
    <Link
      className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-4 gap-y-1"
      to={conversationPath(item.org, conversation.with)}
      data-testid="direct.conversation"
      data-unread={conversation.unread}
    >
      <span className="min-w-0 break-words font-medium" data-testid="direct.conversation.name">
        {item.name}
      </span>
      {conversation.unread > 0 && (
        <span className="font-mono text-xs font-semibold text-gray-900" data-testid="direct.conversation.unread">
          {t('direct.row.unread', { count: formatNumber(conversation.unread, locale) })}
        </span>
      )}
      <span className="font-mono text-xs text-gray-500" data-testid="direct.conversation.count">
        {conversation.messages === 1
          ? t('direct.row.messages.one')
          : t('direct.row.messages', { count: formatNumber(conversation.messages, locale) })}
      </span>
      {conversation.lastAt !== 0 && (
        <span className="ml-auto font-mono text-xs text-gray-500">
          <TimeLabel at={conversation.lastAt} plain testId="direct.conversation.time" />
        </span>
      )}
    </Link>
  );
}

/** The state of a load that is not ready: loading, or the failure as the shared error page (`LoadError`: "Try again",
 *  a fresh sign-in on an expired session, the neutral page for "not found" and "forbidden"). */
export function LoadState({ load, retry }: { readonly load: Load<unknown>; readonly retry: () => void }) {
  const { t } = useI18n();
  if (load.status === 'loading') {
    return (
      <p role="status" className="text-sm text-gray-600" data-testid="direct.loading">
        {t('direct.loading')}
      </p>
    );
  }
  if (load.status === 'ready') return null;
  return <LoadError code={load.code} testId="direct.error" retry={retry} />;
}

/** A failed further page of a full list, above the rows it keeps: the error catalog's title in an alert, as the paged
 *  lists of `usePagedList` show their `code` (members' invites, devices); the end of the list tries again. */
export function MoreError({ code, testId }: { readonly code: string | null; readonly testId: string }) {
  const { error } = useI18n();
  if (code === null) return null;
  return (
    <p role="alert" className="text-red-800" data-testid={testId} data-code={code}>
      {error(code).title}
    </p>
  );
}

/** The loaded conversations of `org` with the names of the other persons (`all`: the full list's pages). */
function useItems(org: string, all = false) {
  const { t } = useI18n();
  const view = useOrgView(org);
  const directory = useDirectory(org, view.state !== null);
  const { load, reload: retry, more, busy, moreError } = useConversations(org, all);
  const items = useMemo(
    () =>
      load.status === 'ready'
        ? load.data.conversations.map((conversation): Item => ({
            org,
            conversation,
            name: personName(t, directory, conversation.with),
          }))
        : [],
    [load, org, t, directory],
  );
  return { load, retry, more, busy, moreError, items };
}

/** "Write to": the other active members of the organization, and the way into the conversation with the chosen one. */
function StartConversation({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const fieldId = useId();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const others = useMemo(
    () => (state === null || userId === null ? [] : memberRows(state, userId, directory).filter((row) => !row.isMe)),
    [state, userId, directory],
  );
  const [chosen, setChosen] = useState('');
  if (state === null) return null;
  if (others.length === 0) {
    return (
      <p className="text-sm text-gray-600" data-testid="direct.start.none">
        {t('direct.start.none')}
      </p>
    );
  }
  return (
    <form
      className="flex flex-wrap items-end gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (chosen !== '') navigate(conversationPath(org, chosen));
      }}
      data-testid="direct.start"
    >
      <div className="flex min-w-0 flex-col gap-1">
        <label htmlFor={fieldId} className="text-xs text-gray-500">
          {t('direct.start.label')}
        </label>
        <PickerSelect
          id={fieldId}
          className="min-h-11 w-full min-w-0 max-w-[560px] rounded-[10px] border border-gray-300 bg-white px-4 text-sm"
          options={[
            { value: '', label: t('direct.start.choose') },
            ...others.map((row) => ({ value: row.id, label: memberName(t, row) })),
          ]}
          value={chosen}
          onChange={setChosen}
          testId="direct.start.member"
          overlay
        />
      </div>
      <button type="submit" className={PRIMARY} disabled={chosen === ''} data-testid="direct.start.open">
        {t('direct.start.open')}
      </button>
    </form>
  );
}

/** The design's two-pane page of the messages: `member`'s conversation (none: the empty card) beside the card
 *  "Conversations" (module comment). */
export function MessagesFrame({ org, member }: { readonly org: string; readonly member?: string }) {
  const { t, locale } = useI18n();
  // one read of the conversations: the landing page's newest one is the first of the same answer
  const { load, retry, items } = useItems(org);
  const shown = member ?? (load.status === 'ready' ? (load.data.conversations[0]?.with ?? null) : null);
  return (
    <main className={PAGE} data-testid="direct.screen">
      <PageHead title={t('direct.title')} testId="direct.head" />
      <div className="flex min-w-0 flex-col gap-6 lg:grid lg:grid-cols-[minmax(0,1fr)_18rem] lg:items-start">
        {shown !== null ? (
          <ConversationPane key={`${org}/${shown}`} org={org} member={shown} />
        ) : (
          load.status === 'ready' && (
            <section className={CARD} aria-label={t('direct.title')}>
              <p className={`${CARD_BODY} pt-4 text-sm text-gray-600`} data-testid="direct.empty">
                {t('direct.empty')}
              </p>
            </section>
          )
        )}
        <section className={CARD} aria-labelledby="direct-conversations-title" data-testid="direct.side">
          <div className={CARD_HEAD}>
            <h2 id="direct-conversations-title" className={CARD_TITLE}>
              {t('direct.list.label')}
            </h2>
            {load.status === 'ready' && (
              <span className={COUNT} data-testid="direct.overview.figure.conversations">
                {formatNumber(load.data.total, locale)}
              </span>
            )}
          </div>
          <div className={CARD_BODY}>
            <LoadState load={load} retry={retry} />
            {load.status === 'ready' && (
              // both figures and "Show all {n}" are the hub's counts (`unread`, `total`), never the length of a page
              <div className="flex min-w-0 flex-col gap-2" data-testid="direct.overview">
                {load.data.unread > 0 && (
                  <p className="text-sm text-gray-700" data-testid="direct.overview.figure.unread">
                    {t('direct.row.unread', { count: formatNumber(load.data.unread, locale) })}
                  </p>
                )}
                {items.length === 0 ? null : (
                  // the newest ten conversations, each a link to its page; the one shown is marked
                  <OverviewList
                    items={items}
                    getKey={keyOf}
                    Row={ConversationRow}
                    label={t('direct.list.label')}
                    framed={false}
                    rowAttributes={(item) => ({
                      className: `-mx-4 ${item.conversation.with === shown ? 'bg-gray-50' : ''}`,
                      'data-current': item.conversation.with === shown,
                    })}
                    testId="direct.list"
                  />
                )}
                {load.data.total > OVERVIEW_LIMIT && (
                  <Link
                    className={LINK}
                    to={`${messagesPath(org)}/all`}
                    data-testid="direct.overview.show-all"
                    data-total={load.data.total}
                  >
                    {t('calm.overview.show-all', { count: formatNumber(load.data.total, locale) })}
                  </Link>
                )}
              </div>
            )}
            <StartConversation org={org} />
          </div>
        </section>
      </div>
    </main>
  );
}

/** The landing page `/o/:org/messages`: the newest conversation in the two-pane page (none yet: the empty card). */
export function MessagesScreen() {
  const { org } = useParams() as { readonly org: string };
  return <MessagesFrame org={org} />;
}

const byNewest = (a: Item, b: Item): number =>
  b.conversation.lastAt - a.conversation.lastAt ||
  Number(a.conversation.with < b.conversation.with) - Number(a.conversation.with > b.conversation.with);

export function ConversationsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { load, retry, more, busy, moreError, items } = useItems(org, true);
  const sorts = useMemo(
    (): SortDef<Item>[] => [
      { id: 'newest', label: t('direct.sort.newest'), compare: byNewest },
      { id: 'name', label: t('direct.sort.name'), compare: byText((item) => item.name, locale) },
    ],
    [t, locale],
  );
  const hasMore = load.status === 'ready' && load.data.nextBefore !== null;
  const failed = moreError !== null;
  useWholeList(sorts, { hasMore, loading: busy, failed, loadMore: more });
  return (
    <FullListPage<Item>
      title={t('direct.all.title')}
      back={{ to: messagesPath(org), label: t('direct.title') }}
      intro={<MoreError code={moreError} testId="direct.all.more-error" />}
      listId="messages.conversations"
      items={items}
      getKey={keyOf}
      Row={ConversationRow}
      text={(item) => item.name}
      searchLabel={t('direct.all.search')}
      sorts={sorts}
      ready={load.status === 'ready'}
      hasMore={hasMore}
      loading={busy}
      failed={failed}
      onLoadMore={more}
      empty={
        load.status === 'ready' ? (
          <p className="text-sm text-gray-600" data-testid="direct.empty">
            {t('direct.empty')}
          </p>
        ) : (
          <LoadState load={load} retry={retry} />
        )
      }
      testId="direct.all"
    />
  );
}
