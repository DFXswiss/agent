// Claude Code item `session.hook`: a hook decision outside a run of tool calls (`core/chat/claude.ts` `groupTools`).
// A denial is drawn as Claude Code draws it; every other decision and the routine summaries only in the detailed
// transcript (`parts/Hook.tsx`).
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useDetailed } from '../task-tabs/terminal/look';
import { Denied, HookLine, isDenial } from './parts/Hook';

function Hook({ item }: ChatItemProps) {
  const detailed = useDetailed();
  const timeline = item as TimelineItem;
  if (detailed) return <HookLine item={timeline} />;
  return isDenial(timeline) ? <Denied items={[timeline]} /> : null;
}

export const claudeItem: ChatItem = { kind: 'session.hook', Component: Hook };
