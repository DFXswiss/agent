// Claude Code item `browser.state` (06-web.md section 5.4b, ADR-085 section 7): the browser session in Claude Code's
// manner is a lazy chunk (`browser/ClaudeState.tsx`), as the chat's card is, so the platform browser adds next to
// nothing to the start of the app (06-web.md section 12.2).
import { lazy, Suspense } from 'react';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { ClaudeLine } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';

const ClaudeState = lazy(() => import('../browser/ClaudeState'));

function State({ item }: ChatItemProps) {
  const { t } = useI18n();
  return (
    <ChunkBoundary
      fallback={
        <ClaudeLine color={CLAUDE.error} role="alert" testId="browser.chunk-unavailable">
          {t('app.screen-unavailable.title')}
        </ClaudeLine>
      }
    >
      <Suspense fallback={null}>
        <ClaudeState item={item} />
      </Suspense>
    </ChunkBoundary>
  );
}

export const claudeItem: ChatItem = { kind: 'browser.state', Component: State };
