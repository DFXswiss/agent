// The messages of the community (14-community.md section 6): newest at the top (the DFX Work design: the composer
// above them), grouped by day - the day's label stands above its newest message;
// each with the sender's initials, the display name, the sender mark, the word "Moderator" for moderators and the
// receive time; an own message has a quiet circle and bubble (the DFX Work design's message). A removed message shows "Message removed", one that failed a check "Message could not be verified",
// one not opened yet (no key) a waiting note – never content. The message menu offers the actions the viewer has
// (`MessageActions`). New messages arrive at the top, where the reader already is; after an own post the list shows
// its top again.
//
// The messages are a `WindowedList` newest first (ADR-086 section 1): `WINDOW` rows at first, earlier loaded ones
// `PAGE` at a time below, at most `MAX_ROWS` rendered; the newest message of a day carries the day label.
import { useLayoutEffect, useMemo, useRef } from 'react';
import type { Community } from '../../../core/community/engine';
import type { CommunityMessage } from '../../../core/store/slices/community';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { type RowAttributes, type RowProps, WindowedList } from '../../lists/WindowedList';
import { MessageActions } from './MessageActions';
import { initials } from '../../work/Avatar';
import { dayKey, dayLabel, Mark, MessageText, Received } from './parts';

/** Rows rendered at first, rows added by "Show earlier", the cap. */
export const WINDOW = 100;
export const PAGE = 50;
export const MAX_ROWS = 200;

function Body({ message }: { readonly message: CommunityMessage }) {
  const { t } = useI18n();
  if (message.removed) {
    return (
      <p className="italic text-gray-600" data-testid="community.message.removed">
        {t('community.removed')}
      </p>
    );
  }
  if (message.status === 'verified') return <MessageText text={message.text!} />;
  const pending = message.status === 'pending';
  return (
    <p className="italic text-gray-600" data-testid={`community.message.${pending ? 'pending' : 'unverifiable'}`}>
      {t(pending ? 'community.pending' : 'chat.unverifiable')}
    </p>
  );
}

/** One row: the message, whether it starts a day (its day label), and what its menu needs. */
interface Item {
  readonly message: CommunityMessage;
  readonly firstOfDay: boolean;
  readonly me: string | null;
  readonly engine: Community;
  readonly onNotice: (text: string) => void;
}

const sameItem = (a: Item, b: Item): boolean =>
  a.message === b.message && a.firstOfDay === b.firstOfDay && a.me === b.me;

const itemKey = (item: Item): string => String(item.message.seq);

function attributes({ message, me }: Item): RowAttributes {
  const own = message.author === me;
  return {
    className: 'flex min-w-0 flex-col gap-2',
    'data-testid': 'community.message',
    'data-seq': message.seq,
    'data-own': own,
    'data-status': message.removed ? 'removed' : message.status,
  };
}

function DayLabel({ at }: { readonly at: number }) {
  const { t, locale } = useI18n();
  // the day labels ("Today") follow midnight
  const now = useNow(true, 60_000);
  return (
    // a quiet line between the days, no heading (one heading level per page)
    <p className="self-center py-2 font-mono text-xs text-gray-500" data-testid="community.day">
      {dayLabel(at, now, locale, t)}
    </p>
  );
}

function Message({ item }: RowProps<Item>) {
  const { message, me, engine, onNotice } = item;
  const { t } = useI18n();
  const own = message.author === me;
  const name = message.name ?? t('community.unknown');
  return (
    <>
      {item.firstOfDay && <DayLabel at={message.at} />}
      {/* the design's message: the sender's initials in a 32 px circle (an own message's quiet), beside it the bubble
          with the sender line (name, mark, time, menu) above the text */}
      <div className="grid min-w-0 grid-cols-[32px_minmax(0,1fr)] gap-4">
        <span
          className={`grid h-8 w-8 place-items-center rounded-full text-[11px] font-semibold ${own ? 'bg-gray-100 text-gray-900' : 'bg-gray-900 text-white'}`}
          aria-hidden="true"
          data-testid="community.message.avatar"
        >
          {initials(message.name)}
        </span>
        <article
          className={`flex min-w-0 max-w-[760px] flex-col gap-2 rounded-xl border border-gray-200 p-4 ${own ? 'bg-gray-50' : 'bg-white'}`}
        >
          <header className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-600">
            {message.name !== null && (
              <span className="break-all font-semibold text-gray-900" data-testid="community.message.name">
                {message.agent === true ? t('community.agent-of', { name: message.name }) : message.name}
              </span>
            )}
            <Mark user={message.author} testId="community.message.mark" />
            {message.moderator && (
              <span className="text-xs font-medium text-gray-700" data-testid="community.message.moderator">
                {t('community.moderator')}
              </span>
            )}
            <Received at={message.at} testId="community.message.time" />
            <span className="ml-auto">
              <MessageActions message={message} name={name} engine={engine} onNotice={onNotice} />
            </span>
          </header>
          <Body message={message} />
        </article>
      </div>
    </>
  );
}

export function Messages({
  messages,
  me,
  engine,
  onNotice,
}: {
  readonly messages: readonly CommunityMessage[];
  readonly me: string | null;
  readonly engine: Community;
  readonly onNotice: (text: string) => void;
}) {
  const { t } = useI18n();
  const top = useRef<HTMLDivElement>(null);
  const newest = messages[messages.length - 1];
  const shown = useRef<number | null>(null);
  // after an own post the list shows its top, where the post is (new messages of others never move the reader)
  useLayoutEffect(() => {
    if (newest === undefined || newest.seq === shown.current) return;
    const first = shown.current === null;
    shown.current = newest.seq;
    if (!first && newest.author === me) top.current?.scrollIntoView?.({ block: 'nearest' });
  }, [newest, me]);
  const items = useMemo(() => {
    // newest first; a message opens its day when the one above it (newer) is of another day
    const ordered = [...messages].reverse();
    return ordered.map((message, index): Item => ({
      message,
      firstOfDay: index === 0 || dayKey(ordered[index - 1]!.at) !== dayKey(message.at),
      me,
      engine,
      onNotice,
    }));
  }, [messages, me, engine, onNotice]);
  return (
    <section aria-label={t('community.list.label')} className="flex flex-col gap-4" data-testid="community.messages">
      <div ref={top} />
      <WindowedList
        listId="community.messages"
        items={items}
        getKey={itemKey}
        Row={Message}
        same={sameItem}
        newest="start"
        size={WINDOW}
        page={PAGE}
        maxRows={MAX_ROWS}
        className="flex flex-col gap-2"
        rowAttributes={attributes}
        testId="community.list"
      />
    </section>
  );
}
