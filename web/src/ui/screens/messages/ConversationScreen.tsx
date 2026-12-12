// One conversation of direct messages (ADR-1050), a calm page (ADR-796): the landing page `/o/:org/messages/:member`
// opens with its figures (the hub's unread count, the time of the newest message), the newest ten messages in the
// order of a chat (oldest of them at the top) and "Show all {n}", then the composer; the whole conversation is the
// sub-page `/o/:org/messages/:member/all`, newest first, with a search in the texts, the order and "Load more".
//
// A message shows who wrote it ("You", the other person's name, marked when an agent of the person signed it), "New"
// while the signed-in person has not read it, its time (a chat shows the clock, the date in front when not today), the
// message it answers and its text; one that failed a check shows "Message could not be verified", never content. While
// the page is visible, the newest unread message from the other person is marked read (the hub counts). The composer
// sends to the other person while both are members (Enter sends, Shift+Enter breaks the line, a counter near the
// limit, "Reply" on a message answers it); a refused send keeps the text, and the same text after a failure whose
// outcome is unknown sends the same sealed message again.
import '../../../core/i18n/lazy/direct';
import '../../../core/i18n/lazy/names';
import { type KeyboardEvent, useEffect, useId, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { exactTime } from '../../../core/calm/time';
import { cleanText, MAX_TEXT_CHARS } from '../../../core/crypto/community';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { Sealed } from '../../../core/crypto/signed';
import { type DirectMessage, type Draft, markRead, sealDraft, sendSealed } from '../../../core/direct/messages';
import { USER } from '../../../core/log/state';
import { HubError } from '../../../core/net/signedFetch';
import { sendErrorCode } from '../../../core/tasks/send';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAboveKeyboard } from '../../responsive/keyboard';
import { useAppEnv } from '../../shell/context';
import { usePageVisible } from '../community/CommunityScreen';
import { MessageText } from '../community/parts';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { useConversations, useThread } from './data';
import { conversationPath, LoadState, messagesPath, personName } from './MessagesScreen';

/** The counter appears when at most this share of the limit is left. */
export const NEAR_LIMIT = 0.1;
/** The most characters of the message a reply quotes. */
export const QUOTE_CHARS = 80;

const length = (text: string): number => [...text].length;

/** The first `QUOTE_CHARS` characters of a text, on one line. */
export function quote(text: string): string {
  const line = text.replace(/\s+/g, ' ');
  return length(line) > QUOTE_CHARS ? `${[...line].slice(0, QUOTE_CHARS).join('')}…` : line;
}

interface Item {
  readonly message: DirectMessage;
  /** The signed-in person (null while signed out). */
  readonly me: string | null;
  readonly name: string;
  /** The loaded messages by ID (the message a reply answers). */
  readonly byId: ReadonlyMap<string, DirectMessage>;
  /** Answers the message; null where the page has no composer. */
  readonly onReply: ((message: DirectMessage) => void) | null;
}

const keyOf = (item: Item): string => item.message.id;

function rowAttributes({ message, me }: Item) {
  return { 'data-own': message.from === me, 'data-status': message.status, 'data-unread': message.unread };
}

function Sender({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const { message, me, name } = item;
  const who = message.from === me ? t('direct.message.you') : name;
  return (
    <span className="break-words font-semibold" data-testid="direct.message.from" data-agent={message.agent}>
      {message.agent ? t('direct.message.agent', { name: who }) : who}
    </span>
  );
}

function Answered({ item }: { readonly item: Item }) {
  const { t } = useI18n();
  const replyTo = item.message.replyTo;
  if (replyTo === null) return null;
  const answered = item.byId.get(replyTo);
  return (
    <p className="border-l-2 border-gray-300 pl-2 text-sm text-gray-600" data-testid="direct.message.reply-to">
      {answered?.text === null || answered === undefined
        ? t('direct.reply.earlier')
        : t('direct.reply.to', { text: quote(answered.text) })}
    </p>
  );
}

function MessageRow({ item }: RowProps<Item>) {
  const { t, locale } = useI18n();
  const { message, onReply } = item;
  return (
    <article className="flex min-w-0 flex-col gap-1" data-testid="direct.message">
      <header className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <Sender item={item} />
        {message.unread && (
          <span
            className="rounded bg-blue-100 px-1.5 text-xs font-medium text-blue-900"
            data-testid="direct.message.new"
          >
            {t('direct.message.new')}
          </span>
        )}
        {message.at !== 0 && (
          <span className="text-xs text-gray-600">
            <TimeLabel at={message.at} variant="log" testId="direct.message.time" />
          </span>
        )}
        {onReply !== null && message.status === 'verified' && (
          <button
            type="button"
            className="ml-auto min-h-11 text-sm underline"
            onClick={() => onReply(message)}
            aria-label={t('direct.message.reply.label', {
              time: exactTime(message.at, { locale, timeZone: localTimeZone() }),
            })}
            data-testid="direct.message.reply"
          >
            {t('direct.message.reply')}
          </button>
        )}
      </header>
      <Answered item={item} />
      {message.status === 'verified' ? (
        <MessageText text={message.text!} />
      ) : (
        <p className="italic text-gray-600" data-testid="direct.message.unverifiable">
          {t('direct.message.unverifiable')}
        </p>
      )}
    </article>
  );
}

/** The route's organization and other person, the names, and the loaded conversation. */
function useConversation() {
  const { org, member } = useParams() as { readonly org: string; readonly member: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const thread = useThread(org, member, state !== null && userId !== null);
  const name = personName(t, directory, member);
  // the other person may receive messages while both are active user members (ADR-1050 section 2)
  const writable = state !== null && member !== userId && state.member(member)?.kind === USER;
  return { org, member, me: userId, name, writable, known: state !== null, thread };
}

type Status =
  | { readonly kind: 'idle' }
  | { readonly kind: 'sending' }
  | { readonly kind: 'error'; readonly code: string; readonly retryAfter: number | null };

interface Kept {
  readonly text: string;
  readonly replyTo: string | null;
  readonly sealed: Sealed;
}

function Composer(props: {
  readonly org: string;
  readonly to: string;
  readonly name: string;
  readonly replyTo: DirectMessage | null;
  readonly onCancelReply: () => void;
  readonly onSent: () => void;
}) {
  const { org, to, name, replyTo, onCancelReply, onSent } = props;
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const online = useStore((state) => state.connection.online, app.store);
  const [text, setText] = useState('');
  const [status, setStatus] = useState<Status>({ kind: 'idle' });
  const kept = useRef<Kept | null>(null);
  const form = useRef<HTMLFormElement>(null);
  useAboveKeyboard(form);
  const fieldId = useId();
  const cleaned = cleanText(text);
  const left = MAX_TEXT_CHARS - length(cleaned);
  const sending = status.kind === 'sending';
  const disabled = sending || !online || cleaned === '' || left < 0;

  const send = async () => {
    if (disabled) return;
    setStatus({ kind: 'sending' });
    const draft: Draft = { org, to, text: cleaned, replyTo: replyTo?.id ?? null };
    const last = kept.current;
    const remember = (sealed: Sealed) => {
      kept.current = { text: cleaned, replyTo: draft.replyTo, sealed };
    };
    try {
      const sealed =
        last !== null && last.text === cleaned && last.replyTo === draft.replyTo
          ? last.sealed
          : await sealDraft(app.tasks, draft);
      remember(sealed);
      await sendSealed(app.tasks, draft, sealed, remember);
      kept.current = null;
      // what was typed while the message was sent stays
      setText((current) => (cleanText(current) === cleaned ? '' : current));
      setStatus({ kind: 'idle' });
      onSent();
    } catch (failure) {
      const code = sendErrorCode(failure);
      // only a failure whose outcome is unknown may be repeated with the same bytes
      if (code !== 'unavailable' && code !== 'rate_limited') kept.current = null;
      const retryAfter = failure instanceof HubError ? failure.retryAfter : null;
      setStatus({ kind: 'error', code, retryAfter });
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  };

  return (
    <form
      ref={form}
      className="flex flex-col gap-2 border-t border-gray-200 pt-3"
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
      data-testid="direct.composer"
    >
      {replyTo !== null && (
        <p className="flex flex-wrap items-center gap-2 text-sm text-gray-700" data-testid="direct.composer.replying">
          {/* only a verified message, which has its text, offers "Reply" */}
          <span className="min-w-0 break-words">{t('direct.replying', { text: quote(replyTo.text!) })}</span>
          <button
            type="button"
            className="min-h-11 underline"
            onClick={onCancelReply}
            data-testid="direct.composer.replying.cancel"
          >
            {t('direct.replying.cancel')}
          </button>
        </p>
      )}
      <label htmlFor={fieldId} className="sr-only">
        {t('direct.composer.label', { name })}
      </label>
      <textarea
        id={fieldId}
        className="min-h-20 w-full rounded border border-gray-300 p-2"
        placeholder={t('direct.composer.placeholder')}
        value={text}
        rows={3}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        aria-describedby={`${fieldId}-hint`}
        data-testid="direct.composer.text"
      />
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="submit"
          className="min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50"
          disabled={disabled}
          data-testid="direct.composer.send"
        >
          {!online ? t('direct.composer.offline') : sending ? t('direct.composer.sending') : t('direct.composer.send')}
        </button>
        <span id={`${fieldId}-hint`} className="text-xs text-gray-600">
          {t('direct.composer.hint')}
        </span>
        {left <= MAX_TEXT_CHARS * NEAR_LIMIT && (
          <span
            className={`ml-auto text-sm ${left < 0 ? 'font-semibold text-red-800' : 'text-gray-700'}`}
            aria-live="polite"
            data-testid="direct.composer.counter"
          >
            {left < 0 ? t('direct.composer.over', { count: -left }) : t('direct.composer.left', { count: left })}
          </span>
        )}
      </div>
      {status.kind === 'error' && (
        <div
          role="alert"
          className="rounded border border-red-200 bg-red-50 p-3 text-red-900"
          data-testid="direct.composer.error"
          data-code={status.code}
        >
          {status.code === 'rate_limited' ? (
            <p>
              {status.retryAfter === null
                ? t('direct.rate.short')
                : t('direct.rate', { seconds: Math.max(1, status.retryAfter) })}
            </p>
          ) : (
            <>
              <p className="font-semibold">{error(status.code).title}</p>
              <p>{error(status.code).body}</p>
            </>
          )}
        </div>
      )}
    </form>
  );
}

/** The newest unread message from `other`, while the page is visible, is marked read once; the hub's figures follow. */
function useMarkRead(org: string, other: string, messages: readonly DirectMessage[], reload: () => void): void {
  const { app } = useAppEnv();
  const visible = usePageVisible();
  const tried = useRef<string | null>(null);
  const newest = messages.find((message) => message.unread && message.from === other)?.id ?? null;
  useEffect(() => {
    if (!visible || newest === null || tried.current === newest) return;
    tried.current = newest;
    markRead(app.tasks, org, other, newest).then(reload, () => undefined);
  }, [app, org, other, newest, visible, reload]);
}

const byId = (messages: readonly DirectMessage[]): ReadonlyMap<string, DirectMessage> =>
  new Map(messages.map((message) => [message.id, message]));

export function ConversationScreen() {
  const { org, member, me, name, writable, known, thread } = useConversation();
  const { t, locale } = useI18n();
  const [conversations] = useConversations(org);
  const [replyTo, setReplyTo] = useState<DirectMessage | null>(null);
  const { load, reload } = thread;
  const messages = useMemo(() => (load.status === 'ready' ? load.data.messages : []), [load]);
  useMarkRead(org, member, messages, reload);
  const loaded = useMemo(() => byId(messages), [messages]);
  const items = useMemo(
    () =>
      messages
        .slice(0, OVERVIEW_LIMIT)
        .reverse()
        .map((message): Item => ({ message, me, name, byId: loaded, onReply: writable ? setReplyTo : null })),
    [messages, me, name, loaded, writable],
  );
  // the number of messages is the hub's figure of the conversation (its row of the conversations)
  const entry =
    conversations.status === 'ready'
      ? conversations.data.conversations.find((conversation) => conversation.with === member)
      : undefined;
  const total = Math.max(entry?.messages ?? 0, messages.length);
  const newest = messages[0];
  const figures =
    load.status === 'ready'
      ? [
          { id: 'unread', label: t('direct.figure.unread'), value: formatNumber(load.data.unread, locale) },
          ...(newest !== undefined && newest.at !== 0
            ? [{ id: 'last', label: t('direct.figure.last'), value: <TimeLabel at={newest.at} testId="direct.last" /> }]
            : []),
        ]
      : [];
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-3xl flex-col gap-4 p-4" data-testid="direct.conversation.screen">
      <header className="flex flex-col gap-1">
        <Link
          className="inline-flex min-h-11 items-center gap-1 self-start text-sm text-blue-800 underline"
          to={messagesPath(org)}
          data-testid="direct.back"
        >
          <span aria-hidden="true">←</span>
          {t('direct.conversation.back')}
        </Link>
        <h1 className="break-words text-xl font-semibold">{t('direct.conversation.title', { name })}</h1>
      </header>
      {known && !writable && (
        <p className="text-sm text-gray-700" data-testid="direct.not-member">
          {t('direct.conversation.not-member')}
        </p>
      )}
      <LoadState load={load} retry={reload} />
      {load.status === 'ready' && (
        <Overview figures={figures} total={total} allTo={`${conversationPath(org, member)}/all`} testId="direct.thread">
          {items.length === 0 ? (
            <p className="text-sm text-gray-600" data-testid="direct.conversation.empty">
              {t('direct.conversation.empty')}
            </p>
          ) : (
            <OverviewList
              items={items}
              getKey={keyOf}
              Row={MessageRow}
              label={t('direct.messages.label')}
              rowAttributes={rowAttributes}
              testId="direct.messages"
            />
          )}
        </Overview>
      )}
      {writable && (
        <Composer
          org={org}
          to={member}
          name={name}
          replyTo={replyTo}
          onCancelReply={() => setReplyTo(null)}
          onSent={() => {
            setReplyTo(null);
            reload();
          }}
        />
      )}
    </main>
  );
}

export function ThreadScreen() {
  const { org, member, me, name, thread } = useConversation();
  const { t } = useI18n();
  const { load, reload, more, busy } = thread;
  const messages = useMemo(() => (load.status === 'ready' ? load.data.messages : []), [load]);
  const items = useMemo(() => {
    const known = byId(messages);
    return messages.map((message): Item => ({ message, me, name, byId: known, onReply: null }));
  }, [messages, me, name]);
  const sorts = useMemo(
    (): SortDef<Item>[] => [
      { id: 'newest', label: t('direct.messages.sort.newest'), compare: (a, b) => b.message.at - a.message.at },
      { id: 'oldest', label: t('direct.messages.sort.oldest'), compare: (a, b) => a.message.at - b.message.at },
    ],
    [t],
  );
  return (
    <FullListPage<Item>
      title={t('direct.messages.all.title', { name })}
      back={{ to: conversationPath(org, member), label: t('direct.conversation.title', { name }) }}
      listId="messages.thread"
      items={items}
      getKey={keyOf}
      Row={MessageRow}
      rowAttributes={rowAttributes}
      text={(item) => item.message.text ?? ''}
      searchLabel={t('direct.messages.all.search')}
      sorts={sorts}
      ready={load.status === 'ready'}
      hasMore={load.status === 'ready' && load.data.nextBefore !== null}
      loading={busy}
      onLoadMore={more}
      empty={
        load.status === 'ready' ? (
          <p className="text-sm text-gray-600" data-testid="direct.conversation.empty">
            {t('direct.conversation.empty')}
          </p>
        ) : (
          <LoadState load={load} retry={reload} />
        )
      }
      testId="direct.thread.all"
    />
  );
}
