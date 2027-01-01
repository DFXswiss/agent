// One conversation of direct messages (ADR-1050), a calm page (ADR-796) in the DFX Work design's layout: the landing
// page `/o/:org/messages/:member` is the card "Conversation with <name>" (the hub's unread count in its head), the
// composer at its top and below it the newest `MESSAGES_SHOWN` messages, newest first as the design's feed, each with the sender's
// initials beside its bubble, then "Show all {n}"; the whole conversation is the
// sub-page `/o/:org/messages/:member/all`, newest first, with a search in the texts and the order.
//
// A message shows who wrote it ("You", the other person's name, marked when an agent of the person signed it), "New"
// while the signed-in person has not read it, its time (a chat shows the clock, the date in front when not today), the
// message it answers and its text; one that failed a check shows "Message could not be verified", never content. On the
// landing page a text longer than one short line shows its beginning (`previewOf`) in the line of its sender, and the
// whole text opens below that line on request (closed by default), so long messages keep the page short (ADR-796 C2,
// C6); the preview breaks into lines on a narrow phone instead of widening the page (C12). The full list shows every
// text whole. While the page is visible, the read position moves to the newest unread
// message from the other person among those shown: the hub marks it and every older message of that person as read
// (`until`, ADR-1050), also older ones the page does not show, and counts again. The composer (the shared `TextComposer`) sends to the other person while both are members
// (Enter sends, Shift+Enter breaks the line, a counter near the limit, "Reply" on a message answers it); a refused send
// keeps the text, and the same text after a failure whose outcome is unknown sends the same sealed message again.
import '../../../core/i18n/lazy/direct';
import '../../../core/i18n/lazy/names';
import { type ReactElement, useEffect, useMemo, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { exactTime } from '../../../core/calm/time';
import { MAX_TEXT_CHARS } from '../../../core/crypto/community';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import type { Sealed } from '../../../core/crypto/signed';
import { type DirectMessage, type Draft, markRead, sealDraft, sendSealed } from '../../../core/direct/messages';
import { USER } from '../../../core/log/state';
import { sendErrorCode } from '../../../core/tasks/send';
import { Disclosure } from '../../calm/Disclosure';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { useWholeList } from '../../calm/orders';
import { Overview, OverviewList } from '../../calm/Overview';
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
import { LoadState, MessagesFrame, MoreError } from './MessagesScreen';
import { conversationPath } from './paths';
import { initials } from '../../work/Avatar';
import { CARD, CARD_BODY, CARD_HEAD, CARD_TITLE, COUNT, QUIET } from '../task/look';

/** The most characters of the message a reply quotes. */
export const QUOTE_CHARS = 80;

const length = (text: string): number => [...text].length;

/** The most characters of the preview of a long text on the landing page: it fits the line of its sender and time. */
export const PREVIEW_CHARS = 48;

/** The newest messages the landing page shows (ADR-796 C2, C3): a message is a card with its sender line, so ten of them
 *  made the page 1 493 px high on the desktop and 2 711 px on the phone in the volume gate, over its 1 385 and 2 532;
 *  every message is on the full list one link away ("Show all {n}"). */
export const MESSAGES_SHOWN = 5;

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
  /** The signed-in person's own name (the initials of an own message). */
  readonly ownName: string;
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
    <span
      className="break-words font-semibold text-gray-900"
      data-testid="direct.message.from"
      data-agent={message.agent}
    >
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
  const own = message.from === item.me;
  // on the landing page a long text is its preview in the line of the sender (one line per message on a desktop); the
  // whole text opens below that line on request (closed by default); the full list shows every text whole
  const short = item.preview && message.status === 'verified' ? previewOf(message.text!) : null;
  return (
    // the design's message: the sender's initials in a 32 px circle (an own message's quiet), beside it the bubble with
    // the sender line (name, "New", time, Reply) above the text
    <div className="grid min-w-0 grid-cols-[32px_minmax(0,1fr)] gap-4">
      <span
        className={`grid h-8 w-8 place-items-center rounded-full text-[11px] font-semibold ${own ? 'bg-gray-100 text-gray-900' : 'bg-gray-900 text-white'}`}
        aria-hidden="true"
        data-testid="direct.message.avatar"
      >
        {initials(own ? item.ownName : item.name)}
      </span>
      <article
        className={`flex min-w-0 flex-col gap-2 rounded-xl border border-gray-200 p-4 ${own ? 'bg-gray-50' : 'bg-white'}`}
        data-testid="direct.message"
      >
        <header className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-600">
          <Sender item={item} />
          {message.unread && (
            <span className="font-semibold text-gray-900" data-testid="direct.message.new">
              {t('direct.message.new')}
            </span>
          )}
          {message.at !== 0 && (
            <span className="font-mono text-xs text-gray-500">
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
              className={`${QUIET} ml-auto`}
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
          <p className="text-sm italic text-gray-600" data-testid="direct.message.unverifiable">
            {t('chat.unverifiable')}
          </p>
        ) : (
          short === null && <MessageText text={message.text!} />
        )}
      </article>
    </div>
  );
}

/** The route's organization and other person, the names, and the loaded conversation, `limit` messages a page. */
function useConversation(of?: { readonly org: string; readonly member: string }, limit?: number) {
  const params = useParams() as { readonly org: string; readonly member: string };
  const { org, member } = of ?? params;
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const thread = useThread(org, member, state !== null && userId !== null, limit);
  const name = personName(t, directory, member);
  const ownName = userId === null ? '' : personName(t, directory, userId);
  // the other person may receive messages while both are active user members (ADR-1050 section 2)
  const writable = state !== null && member !== userId && state.member(member)?.kind === USER;
  return { org, member, me: userId, name, ownName, writable, known: state !== null, thread };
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
 * newest `MESSAGES_SHOWN` of the landing page) is sent once as `until`; the hub marks it and every older message of that person as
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

/** The card "Conversation with <name>" of the design's two-pane page: the composer on top, the newest messages,
 *  newest first, and "Show all {n}". The landing page shows it for the newest conversation, a conversation's page for
 *  its person; mounted anew per conversation (its key), so nothing of one reaches another. */
export function ConversationPane({
  org: shownOrg,
  member: shownMember,
}: {
  readonly org: string;
  readonly member: string;
}) {
  const { org, member, me, name, ownName, writable, known, thread } = useConversation(
    { org: shownOrg, member: shownMember },
    MESSAGES_SHOWN,
  );
  const { t, locale } = useI18n();
  const [replyTo, setReplyTo] = useState<DirectMessage | null>(null);
  const { load, reload } = thread;
  const messages = useMemo(() => (load.status === 'ready' ? load.data.messages : []), [load]);
  // the newest `MESSAGES_SHOWN`, newest first as the hub pages them and as the design's feed shows them
  const shown = useMemo(() => messages.slice(0, MESSAGES_SHOWN), [messages]);
  useMarkRead(org, member, shown, reload);
  const loaded = useMemo(() => byId(messages), [messages]);
  const items = useMemo(
    () =>
      shown.map((message): Item => ({
        message,
        preview: true,
        me,
        name,
        ownName,
        byId: loaded,
        onReply: writable ? setReplyTo : null,
      })),
    [shown, me, name, ownName, loaded, writable],
  );
  const unread = load.status === 'ready' ? load.data.unread : 0;
  return (
    <section
      className={CARD}
      aria-labelledby="direct-conversation-title"
      data-testid="direct.conversation.screen"
      data-member={member}
    >
      <div className={CARD_HEAD}>
        <h2 id="direct-conversation-title" className={CARD_TITLE}>
          {t('direct.conversation.title', { name })}
        </h2>
        {unread > 0 && (
          <span className={COUNT} data-testid="direct.thread.figure.unread">
            {t('direct.row.unread', { count: formatNumber(unread, locale) })}
          </span>
        )}
      </div>
      <div className={CARD_BODY}>
        {known && !writable && (
          <p className="text-sm text-gray-700" data-testid="direct.not-member">
            {t('direct.conversation.not-member')}
          </p>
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
        <LoadState load={load} retry={reload} />
        {load.status === 'ready' && (
          // the number of messages of the whole conversation is the hub's (`total`)
          <Overview
            total={load.data.total}
            limit={MESSAGES_SHOWN}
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
                limit={MESSAGES_SHOWN}
                label={t('direct.messages.label')}
                rowAttributes={rowAttributes}
                testId="direct.messages"
              />
            )}
          </Overview>
        )}
      </div>
    </section>
  );
}

/** The page of one conversation (`/o/:org/messages/:member`): the design's two-pane page with this conversation. */
function Conversation() {
  const { org, member } = useParams() as { readonly org: string; readonly member: string };
  return <MessagesFrame org={org} member={member} />;
}

export const ConversationScreen = perConversation(Conversation);

function ThreadPage() {
  const { org, member, me, name, ownName, thread } = useConversation();
  const { t } = useI18n();
  const { load, reload, more, busy, moreError } = thread;
  const messages = useMemo(() => (load.status === 'ready' ? load.data.messages : []), [load]);
  const items = useMemo(() => {
    const known = byId(messages);
    return messages.map((message): Item => ({
      message,
      preview: false,
      me,
      name,
      ownName,
      byId: known,
      onReply: null,
    }));
  }, [messages, me, name, ownName]);
  const sorts = useMemo(
    (): SortDef<Item>[] => [
      { id: 'newest', label: t('direct.messages.sort.newest'), compare: (a, b) => b.message.at - a.message.at },
      { id: 'oldest', label: t('direct.messages.sort.oldest'), compare: (a, b) => a.message.at - b.message.at },
    ],
    [t],
  );
  const hasMore = load.status === 'ready' && load.data.nextBefore !== null;
  const failed = moreError !== null;
  useWholeList(sorts, { hasMore, loading: busy, failed, loadMore: more });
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
      hasMore={hasMore}
      loading={busy}
      failed={failed}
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
