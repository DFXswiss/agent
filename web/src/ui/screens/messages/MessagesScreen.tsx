// The direct messages of an organization (ADR-1050), a calm page (ADR-796): the landing page `/o/:org/messages` opens
// with its two figures (unread messages and conversations, both the hub's counts), the newest ten conversations and
// "Show all {n}" (the hub's `total`), then the control to write to another member; the full list of conversations is
// the sub-page `/o/:org/messages/all`, read page by page from the hub ("Load more"), with its search by name and its
// order. A row is a link to the conversation (its name, the hub's unread count, the number of messages and the time of
// the newest one).
import '../../../core/i18n/lazy/direct';
import '../../../core/i18n/lazy/names';
import { useId, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import type { Conversation } from '../../../core/direct/messages';
import { formatNumber } from '../../../core/i18n';
import { memberRows } from '../../../core/org/members';
import type { Directory } from '../../../core/tasks/directory';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Overview, OverviewList } from '../../calm/Overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { memberName } from '../members/MembersScreen';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type Load, useConversations } from './data';

/** The path of the conversation with `other` in `org`. */
export const conversationPath = (org: string, other: string): string =>
  `/o/${encodeURIComponent(org)}/messages/${encodeURIComponent(other)}`;

/** The path of the landing page of the messages of `org`. */
export const messagesPath = (org: string): string => `/o/${encodeURIComponent(org)}/messages`;

/** A person's name as the member list shows it (own, provisional or "Name not known yet"), never an ID. */
export function personName(
  t: (key: string, params?: Record<string, string>) => string,
  directory: Directory,
  id: string,
) {
  return memberName(t, { name: directory.members.get(id) ?? null, nameSource: directory.sources.get(id) ?? null });
}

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
      className="flex min-h-11 min-w-0 flex-wrap items-center gap-x-3 gap-y-1"
      to={conversationPath(item.org, conversation.with)}
      data-testid="direct.conversation"
      data-unread={conversation.unread}
    >
      <span className="min-w-0 break-words font-medium" data-testid="direct.conversation.name">
        {item.name}
      </span>
      {conversation.unread > 0 && (
        <span
          className="rounded-full bg-blue-700 px-2 text-xs font-semibold text-white"
          data-testid="direct.conversation.unread"
        >
          {t('direct.row.unread', { count: formatNumber(conversation.unread, locale) })}
        </span>
      )}
      <span className="text-sm text-gray-600" data-testid="direct.conversation.count">
        {conversation.messages === 1
          ? t('direct.row.messages.one')
          : t('direct.row.messages', { count: formatNumber(conversation.messages, locale) })}
      </span>
      {conversation.lastAt !== 0 && (
        <span className="ml-auto text-sm text-gray-600">
          <TimeLabel at={conversation.lastAt} plain testId="direct.conversation.time" />
        </span>
      )}
    </Link>
  );
}

/** The state of a load that is not ready: loading, or the failure with "Try again". */
export function LoadState({ load, retry }: { readonly load: Load<unknown>; readonly retry: () => void }) {
  const { t, error } = useI18n();
  if (load.status === 'loading') {
    return (
      <p role="status" className="text-sm text-gray-600" data-testid="direct.loading">
        {t('direct.loading')}
      </p>
    );
  }
  if (load.status === 'ready') return null;
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2 text-red-800" data-testid="direct.error">
      <span>{error(load.code).title}</span>
      <button type="button" className="min-h-11 underline" onClick={retry} data-testid="direct.retry">
        {t('direct.retry')}
      </button>
    </div>
  );
}

/** The loaded conversations of `org` with the names of the other persons (`all`: the full list's pages). */
function useItems(org: string, all = false) {
  const { t } = useI18n();
  const view = useOrgView(org);
  const directory = useDirectory(org, view.state !== null);
  const { load, reload: retry, more, busy } = useConversations(org, all);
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
  return { load, retry, more, busy, items };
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
      <label htmlFor={fieldId} className="flex min-w-0 flex-col gap-1">
        <span className="text-sm font-medium">{t('direct.start.label')}</span>
        <select
          id={fieldId}
          className="min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2"
          value={chosen}
          onChange={(event) => setChosen(event.target.value)}
          data-testid="direct.start.member"
        >
          <option value="">{t('direct.start.choose')}</option>
          {others.map((row) => (
            <option key={row.id} value={row.id}>
              {memberName(t, row)}
            </option>
          ))}
        </select>
      </label>
      <button
        type="submit"
        className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
        disabled={chosen === ''}
        data-testid="direct.start.open"
      >
        {t('direct.start.open')}
      </button>
    </form>
  );
}

export function MessagesScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { load, retry, items } = useItems(org);
  // both figures and "Show all {n}" are the hub's counts (`unread`, `total`), never the length of the loaded page
  const figures =
    load.status === 'ready'
      ? [
          { id: 'unread', label: t('direct.figure.unread'), value: formatNumber(load.data.unread, locale) },
          {
            id: 'conversations',
            label: t('direct.figure.conversations'),
            value: formatNumber(load.data.total, locale),
          },
        ]
      : [];
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-3xl flex-col gap-4 p-4" data-testid="direct.screen">
      <header className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold">{t('direct.title')}</h1>
        <p className="text-sm text-gray-700">{t('direct.intro')}</p>
      </header>
      <LoadState load={load} retry={retry} />
      {load.status === 'ready' && (
        <Overview figures={figures} total={load.data.total} allTo={`${messagesPath(org)}/all`} testId="direct.overview">
          {items.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="direct.empty">
              {t('direct.empty')}
            </p>
          ) : (
            <OverviewList
              items={items}
              getKey={keyOf}
              Row={ConversationRow}
              label={t('direct.list.label')}
              testId="direct.list"
            />
          )}
        </Overview>
      )}
      <StartConversation org={org} />
    </main>
  );
}

const byNewest = (a: Item, b: Item): number =>
  b.conversation.lastAt - a.conversation.lastAt ||
  Number(a.conversation.with < b.conversation.with) - Number(a.conversation.with > b.conversation.with);

export function ConversationsScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { load, retry, more, busy, items } = useItems(org, true);
  const sorts = useMemo(
    (): SortDef<Item>[] => [
      { id: 'newest', label: t('direct.sort.newest'), compare: byNewest },
      { id: 'name', label: t('direct.sort.name'), compare: (a, b) => a.name.localeCompare(b.name, locale) },
    ],
    [t, locale],
  );
  return (
    <FullListPage<Item>
      title={t('direct.all.title')}
      back={{ to: messagesPath(org), label: t('direct.title') }}
      listId="messages.conversations"
      items={items}
      getKey={keyOf}
      Row={ConversationRow}
      text={(item) => item.name}
      searchLabel={t('direct.all.search')}
      sorts={sorts}
      ready={load.status === 'ready'}
      hasMore={load.status === 'ready' && load.data.nextBefore !== null}
      loading={busy}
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
