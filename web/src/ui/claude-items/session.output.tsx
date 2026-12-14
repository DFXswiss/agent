// Claude Code item `session.output` (reference Claude Code 2.1.330): `●` in the text colour and the message as
// Markdown in Claude Code's manner (headings bold, `-` lists, inline code in the permission blue, code blocks
// without a box; `index.css`), its further lines indented below the bullet. The Markdown is loaded lazily and built
// once the row comes near the viewport (ADR-086), plain text until then; a very long message shows `CLIP_CHARS`
// characters at a time (HOT-05); a cut message says so in a dim line; an output of an analysis task offers "Adopt"
// (ADR-097). The detailed transcript (Ctrl+O) puts the time and the model above it, as Claude Code does.
import { lazy, Suspense } from 'react';
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { AdoptAction } from '../analysis/Adopt';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { useClipped } from '../lists/Clipped';
import { Near } from '../lists/near';
import { LinkedText } from '../task-tabs/chat/LinkedText';
import { Bullet, ClaudeLine } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { SessionMeta } from './parts/common';

const Markdown = lazy(() => import('../task-tabs/chat/Markdown'));

function Output({ item }: ChatItemProps) {
  const timeline = item as TimelineItem;
  const { body, sessionId } = timeline;
  const { t } = useI18n();
  const full = isRecord(body) && typeof body.text === 'string' ? body.text : '';
  const { shown: text, more } = useClipped(full, { controls: 'chat' });
  // the plain text where the chunk cannot be loaded; while it loads, its keys stay text (the Markdown links them a
  // moment later, so each key link is mounted once - WM-06)
  const plain = (keys: boolean) => (
    <p>
      <LinkedText text={text} keys={keys} />
    </p>
  );
  return (
    <div data-testid="chat.output">
      <SessionMeta item={timeline} />
      <Bullet color={CLAUDE.text}>
        <Near text={text}>
          <ChunkBoundary fallback={plain(true)}>
            <Suspense fallback={plain(false)}>
              <Markdown text={text} />
            </Suspense>
          </ChunkBoundary>
        </Near>
        {more}
        {isRecord(body) && body.truncated === true && (
          <ClaudeLine dim testId="chat.output.truncated">
            {t('task.chat.output.truncated')}
          </ClaudeLine>
        )}
        <AdoptAction session={sessionId} text={full} />
      </Bullet>
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'session.output', Component: Output };
