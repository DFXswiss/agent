// Claude Code item `prompt` (ADR-105 addendum of 2026-12-02; reference Claude Code 2.1.330): `❯ text` on Claude Code's
// prompt bar, with its bare URLs as links and `CLIP_CHARS` characters at a time (HOT-05), the files of the prompt below
// it (ADR-109) and, for a withdrawn prompt, a dim `⎿` line with the withdrawal's outcome (ADR-083). Who wrote it and
// when (with "via Telegram" for a prompt of that channel an agent signed, `core/chat/channel.ts`) is the meta line of
// the detailed transcript (Ctrl+O) and stays in the tab Chat. A prompt that still waits in the queue does not reach
// this renderer: the tab draws it below the conversation as Claude Code draws a queued message (`TerminalTab.tsx`), and
// here once it was delivered.
import '../../core/i18n/lazy/channel';
import { promptChannel } from '../../core/chat/channel';
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import { selectWithdrawal } from '../../core/store/slices/queue';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { PromptAttachments } from '../attachments/PromptAttachments';
import { useAuthorName } from '../chat-items/prompt';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useClipped } from '../lists/Clipped';
import { useAppEnv } from '../shell/context';
import { workManagementOn } from '../../core/work/features';
import { mentionClip } from '../../core/work/watchers';
import { MentionText } from '../task-tabs/chat/MentionText';
import { Branch, Meta, PromptBar } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';

export function ClaudePrompt({ item }: ChatItemProps) {
  const { at, author, authorKind, body, eventId, seq } = item as TimelineItem;
  const { app } = useAppEnv();
  const { t } = useI18n();
  const withdrawal = useStore(selectWithdrawal(eventId!), app.store);
  const name = useAuthorName(author);
  const channel = promptChannel(body, authorKind);
  // while work management is on a clip never cuts a mention in half (`mentionClip`), and a mention reads as `@<name>`
  // as in the chat (WM-17); off, the clip and the text of before
  const mentions = useStore(workManagementOn, app.store);
  const { shown, more } = useClipped(isRecord(body) && typeof body.text === 'string' ? body.text : '', {
    controls: 'chat',
    ...(mentions && { boundary: mentionClip }),
  });
  return (
    <div data-testid="claude.prompt" data-withdrawal={withdrawal ?? undefined} data-channel={channel ?? undefined}>
      <Meta at={at} who={channel === null ? name : `${name} · ${t(`channel.via.${channel}`)}`} />
      <PromptBar testId="chat.prompt.text">
        <MentionText text={shown} />
      </PromptBar>
      {more}
      <PromptAttachments seq={seq} body={body} />
      {withdrawal !== null && (
        <Branch color={CLAUDE.inactive} testId="chat.prompt.withdrawal">
          {t(`queue.prompt.${withdrawal}`)}
        </Branch>
      )}
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'prompt', Component: ClaudePrompt };
