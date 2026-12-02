// Chat item `session.hook` (06-web.md section 5.2). The chat shows only `deny` decisions (`core/chat/timeline.ts`), as
// a muted row "Blocked: <tool> (<reason>)". Every other decision and the summaries of the routine calls the guest counts
// (ADR-086 section 3) are shown by the tab "Claude Code" in its detailed transcript (`claude-items/parts/Hook.tsx`,
// ADR-105 addenda of 2026-12-01 and 2026-12-02).
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';

const field = (body: Record<string, unknown>, name: string): string | null =>
  typeof body[name] === 'string' ? (body[name] as string) : null;

function Hook({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t } = useI18n();
  // the chat's timeline holds only denials, records with `decision: "deny"` (`core/chat/timeline.ts` `isDeny`)
  const record = body as Record<string, unknown>;
  const reason = field(record, 'reason');
  const tool = field(record, 'tool') ?? t('task.chat.hook.tool.unknown');
  const text =
    reason === null ? t('task.chat.hook.blocked', { tool }) : t('task.chat.hook.blocked.reason', { tool, reason });
  return (
    <p className="text-sm text-gray-500" data-testid="chat.hook" data-decision="deny">
      {text} <EventTime at={at} />
    </p>
  );
}

export const chatItem: ChatItem = { kind: 'session.hook', Component: Hook };
