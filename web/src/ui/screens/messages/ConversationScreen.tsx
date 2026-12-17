// One conversation of direct messages (ADR-1050), a calm page (ADR-796): the landing page `/o/:org/messages/:member`
// opens with its figures (the hub's unread count, the time of the newest message), the newest ten messages in the
// order of a chat (oldest of them at the top) and "Show all {n}", then the composer; the whole conversation is the
// sub-page `/o/:org/messages/:member/all`, newest first, with a search in the texts, the order and "Load more".
//
// A message shows who wrote it ("You", the other person's name, marked when an agent of the person signed it), "New"
// while the signed-in person has not read it, its time (a chat shows the clock, the date in front when not today), the
// message it answers and its text; one that failed a check shows "Message could not be verified", never content. On the
// landing page a text longer than one short line shows its beginning (`previewOf`) in the line of its sender, and the
// whole text opens below that line on request (closed by default), so ten long messages keep the page short (ADR-796
// C2, C6); the full list shows every text whole. While the page is visible, the read position moves to the newest unread
// message from the other person among the ten shown: the hub marks it and every older message of that person as read
// (`until`, ADR-1050), also older ones the page does not show, and counts again. The composer (the shared `TextComposer`) sends to the other person while both are members
// (Enter sends, Shift+Enter breaks the line, a counter near the limit, "Reply" on a message answers it); a refused send
// keeps the text, and the same text after a failure whose outcome is unknown sends the same sealed message again.
import '../../../core/i18n/lazy/direct';
import '../../../core/i18n/lazy/names';
import { type ReactElement, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { exactTime } from '../../../core/calm/time';
import { MAX_TEXT_CHARS } from '../../../core/crypto/community';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { Sealed } from '../../../core/crypto/signed';
import { type DirectMessage, type Draft, markRead, sealDraft, sendSealed } from '../../../core/direct/messages';
import { USER } from '../../../core/log/state';
import { sendErrorCode } from '../../../core/tasks/send';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { TimeLabel } from '../../calm/TimeLabel';
import { type ComposerTexts, TextComposer } from '../../composer/TextComposer';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { usePageVisible } from '../community/CommunityScreen';
import { MessageText } from '../community/parts';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { useThread } from './data';
import { LoadState, MoreError } from './MessagesScreen';
import { conversationPath, messagesPath } from './paths';

/** The most characters of the message a reply quotes. */
export const QUOTE_CHARS = 80;

const length = (text: string): number => [...text].length;

/** The most characters of the preview of a long text on the landing page: it fits the line of its sender and time. */
export const PREVIEW_CHARS = 48;

/** The first `chars` characters of a text, on one line. */
export function quote(text: string, chars = QUOTE_CHARS): string {
  const line = text.replace(/\s+/g, ' ');
  return length(line) > chars ? `${[...line].slice(0, chars).join('')}…` : line;
}

/**
 * The preview of a text on the landing page (ADR-796 C2: the page stays short however long the messages are): null
 * when the text is one short line that is shown as it is, else its first `PREVIEW_CHARS` characters on one line.
 */
export function previewOf(text: string): string | null {
  const line = quote(text, PREVIEW_CHARS);
  return line === text ? null : line;
}

interface Item {
  readonly message: DirectMessage;
  /** The landing page: a long text shows its preview, the whole text opens on request (closed by default, C6). */
  readonly preview: boolean;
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
  // on the landing page a long text is its preview in the line of the sender (one line per message on a desktop); the
  // whole text opens below that line on request (closed by default); the full list shows every text whole
  const short = item.preview && message.status === 'verified' ? previewOf(message.text!) : null;
  return (
    <article className="flex min-w-0 flex-col gap-1" data-testid="direct.message">
      <header className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
        <Sender item={item} />
        {message.unread && (
          <span className="rounded bg-blue-100 px-2 text-xs font-medium text-blue-900" data-testid="direct.message.new">
            {t('direct.message.new')}
          </span>
        )}
        {message.at !== 0 && (
          <span className="text-xs text-gray-600">
            <TimeLabel at={message.at} variant="log" testId="direct.message.time" />
          </span>
        )}
        {short !== null && (
          <Disclosure summary={short} inline testId="direct.message.more">
            <MessageText text={message.text!} />
          </Disclosure>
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
      {message.status !== 'verified' ? (
        <p className="italic text-gray-600" data-testid="direct.message.unverifiable">
          {t('chat.unverifiable')}
        </p>
      ) : (
        short === null && <MessageText text={message.text!} />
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

const TEXTS: ComposerTexts = {
  label: 'direct.composer.label',
  placeholder: 'direct.composer.placeholder',
  sending: 'direct.composer.sending',
};

/** A sealed message whose send failed with an unknown outcome, with the draft it was sealed from. */
interface Kept {
  readonly draft: Draft;
  readonly sealed: Sealed;
}

/** Whether a kept message was sealed from exactly this draft: the same organization, recipient, text and answer. */
const sameDraft = (a: Draft, b: Draft): boolean =>
  a.org === b.org && a.to === b.to && a.text === b.text && a.replyTo === b.replyTo;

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
  const { t } = useI18n();
  const kept = useRef<Kept | null>(null);

  const send = async (text: string) => {
    const draft: Draft = { org, to, text, replyTo: replyTo?.id ?? null };
    const last = kept.current;
    const remember = (sealed: Sealed) => {
      kept.current = { draft, sealed };
    };
    try {
      const sealed = last !== null && sameDraft(last.draft, draft) ? last.sealed : await sealDraft(app.tasks, draft);
      remember(sealed);
      await sendSealed(app.tasks, draft, sealed, remember);
    } catch (failure) {
      const code = sendErrorCode(failure);
      // only a failure whose outcome is unknown may be repeated with the same bytes
      if (code !== 'unavailable' && code !== 'rate_limited') kept.current = null;
      throw failure;
    }
    kept.current = null;
    onSent();
  };

  return (
    <TextComposer
      onSend={send}
      limit={MAX_TEXT_CHARS}
      codeOf={sendErrorCode}
      texts={TEXTS}
      labelParams={{ name }}
      testId="direct.composer"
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
    </TextComposer>
  );
}

/**
 * The read position: while the page is visible, the newest unread message from `other` among the `shown` ones (the
 * newest ten of the landing page) is sent once as `until`; the hub marks it and every older message of that person as
 * read (a read position, not a set of messages), and the hub's figures follow. Without an unread message from `other`
 * among the shown ones the position does not move. A message is sent once; a mark that failed is tried again with the
 * next answer of the hub (a live frame, a reconnect, "Try again") that still names the message unread - never twice
 * for the same answer, and never again after a mark that succeeded.
 */
function useMarkRead(org: string, other: string, shown: readonly DirectMessage[], reload: () => void): void {
  const { app } = useAppEnv();
  const visible = usePageVisible();
  // the message sent last, the answer it was sent for and, once it failed, `failed`
  const tried = useRef<{ readonly id: string; readonly shown: readonly DirectMessage[]; failed: boolean } | null>(null);
  const newest = shown.find((message) => message.unread && message.from === other)?.id ?? null;
  useEffect(() => {
    const last = tried.current;
    if (!visible || newest === null) return;
    if (last !== null && last.id === newest && (!last.failed || last.shown === shown)) return;
    const attempt = { id: newest, shown, failed: false };
    tried.current = attempt;
    markRead(app.tasks, org, other, newest).then(reload, () => {
      attempt.failed = true;
    });
  }, [app, org, other, newest, visible, reload, shown]);
}

const byId = (messages: readonly DirectMessage[]): ReadonlyMap<string, DirectMessage> =>
  new Map(messages.map((message) => [message.id, message]));

/**
 * The route keeps its element when it moves from one conversation to another (`/o/:org/messages/A` to `…/B`): the key
 * of the organization and the other person mounts a new page per conversation, so nothing of A - the typed text, the
 * message answered, a sealed message kept for a repeat, the loaded pages - reaches B.
 */
function perConversation(Page: () => ReactElement) {
  return function Keyed() {
    const { org, member } = useParams() as { readonly org: string; readonly member: string };
    return <Page key={`${org}/${member}`} />;
  };
}

function Conversation() {
  const { org, member, me, name, writable, known, thread } = useConversation();
  const { t, locale } = useI18n();
  const [replyTo, setReplyTo] = useState<DirectMessage | null>(null);
  const { load, reload } = thread;
  const messages = useMemo(() => (load.status === 'ready' ? load.data.messages : []), [load]);
  // the newest ten, newest first as the hub pages them
  const shown = useMemo(() => messages.slice(0, OVERVIEW_LIMIT), [messages]);
  useMarkRead(org, member, shown, reload);
  const loaded = useMemo(() => byId(messages), [messages]);
  const items = useMemo(
    () =>
      [...shown].reverse().map((message): Item => ({
        message,
        preview: true,
        me,
        name,
        byId: loaded,
        onReply: writable ? setReplyTo : null,
      })),
    [shown, me, name, loaded, writable],
  );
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
    <main
      className="mx-auto flex w-full min-w-0 max-w-3xl flex-col gap-4 p-4 md:gap-6 md:p-6 lg:px-8"
      data-testid="direct.conversation.screen"
    >
      <header className="flex flex-col gap-1">
        <Link
          className="inline-flex min-h-11 items-center gap-1 self-start text-sm text-blue-800 underline"
          to={messagesPath(org)}
          data-testid="direct.back"
        >
          <span aria-hidden="true">←</span>
          {t('direct.conversation.back')}
        </Link>
        <h1 className="break-words text-[26px] leading-8 font-bold tracking-tight">
          {t('direct.conversation.title', { name })}
        </h1>
      </header>
      {known && !writable && (
        <p className="text-sm text-gray-700" data-testid="direct.not-member">
          {t('direct.conversation.not-member')}
        </p>
      )}
      <LoadState load={load} retry={reload} />
      {load.status === 'ready' && (
        // the number of messages of the whole conversation is the hub's (`total`)
        <Overview
          figures={figures}
          total={load.data.total}
          allTo={`${conversationPath(org, member)}/all`}
          testId="direct.thread"
        >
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

export const ConversationScreen = perConversation(Conversation);

function ThreadPage() {
  const { org, member, me, name, thread } = useConversation();
  const { t } = useI18n();
  const { load, reload, more, busy, moreError } = thread;
  const messages = useMemo(() => (load.status === 'ready' ? load.data.messages : []), [load]);
  const items = useMemo(() => {
    const known = byId(messages);
    return messages.map((message): Item => ({ message, preview: false, me, name, byId: known, onReply: null }));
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
      intro={<MoreError code={moreError} testId="direct.thread.all.more-error" />}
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

export const ThreadScreen = perConversation(ThreadPage);
