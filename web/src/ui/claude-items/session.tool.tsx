// Claude Code item `session.tool`: a tool call that is not part of a run (`core/chat/claude.ts` `groupTools`) – an
// edit tool's call whose change is no file item (a failed one, a path outside the workspace; the others are drawn as
// their file change, `withoutFileCalls`), `Agent`/`Task`, `TodoWrite`, `WebFetch` and every other tool Claude Code
// does not fold – drawn on its own as Claude Code draws it (`parts/Tool.tsx`).
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { ToolCall } from './parts/Tool';

function Tool({ item }: ChatItemProps) {
  return <ToolCall item={item as TimelineItem} />;
}

export const claudeItem: ChatItem = { kind: 'session.tool', Component: Tool };
