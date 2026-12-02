// Claude Code item `session.tool`: a tool call that is not part of a run (`core/chat/claude.ts` `groupTools`) – the
// failed call of an edit tool, whose successful calls are file changes – drawn on its own as Claude Code draws it
// (`parts/Tool.tsx`).
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { ToolCall } from './parts/Tool';

function Tool({ item }: ChatItemProps) {
  return <ToolCall item={item as TimelineItem} />;
}

export const claudeItem: ChatItem = { kind: 'session.tool', Component: Tool };
