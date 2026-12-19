// Chat item `session.output` (06-web.md section 5.2): one assistant message, the design's message of the agent
// (`MessageBubble`: the round mark "Ag", "Agent" and the time on its first line), as Markdown (section 2.1 rules; loaded
// lazily, plain text with its URLs as links until then and when the chunk cannot be loaded); a cut message says so. A very long message
// shows `CLIP_CHARS` characters at a time, the rest behind "Show more" (HOT-05); the Markdown is built only once the
// row comes near the viewport (ADR-086 section 1), before that the message's first line is shown. An output of an
// analysis task offers "Adopt" (its whole text into a whiteboard, ADR-097 section 5).
import { lazy, Suspense } from 'react';
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { AdoptAction } from '../analysis/Adopt';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { EventTime } from '../task-tabs/chat/EventTime';
import { LinkedText } from '../task-tabs/chat/LinkedText';
import { useClipped } from '../lists/Clipped';
import { Near } from '../lists/near';
import { MessageBubble } from '../task-tabs/chat/MessageBubble';

const Markdown = lazy(() => import('../task-tabs/chat/Markdown'));

function Output({ item }: ChatItemProps) {
  const { at, body, sessionId } = item as TimelineItem;
  const { t } = useI18n();
  const full = isRecord(body) && typeof body.text === 'string' ? body.text : '';
  const { shown: text, more } = useClipped(full, { controls: 'chat' });
  // the plain text where the chunk cannot be loaded; while it loads, its keys stay text (the Markdown links them a
  // moment later, so each key link is mounted once - WM-06)
  const plain = (keys: boolean) => (
    <p className="whitespace-pre-wrap break-words">
      <LinkedText text={text} keys={keys} />
    </p>
  );
  // the design's message of the agent (`MessageBubble`: the round mark "Ag" and the bubble on the surface)
  return (
    <MessageBubble
      sender="agent"
      sign={t('task.chat.mark.agent')}
      name={t('task.chat.author.agent')}
      time={<EventTime at={at} />}
      testId="chat.output"
    >
      <Near text={text}>
        <ChunkBoundary fallback={plain(true)}>
          <Suspense fallback={plain(false)}>
            <Markdown text={text} />
          </Suspense>
        </ChunkBoundary>
      </Near>
      {more}
      {isRecord(body) && body.truncated === true && (
        <p className="text-xs text-gray-500" data-testid="chat.output.truncated">
          {t('task.chat.output.truncated')}
        </p>
      )}
      <AdoptAction session={sessionId} text={full} />
    </MessageBubble>
  );
}

export const chatItem: ChatItem = { kind: 'session.output', Component: Output };
