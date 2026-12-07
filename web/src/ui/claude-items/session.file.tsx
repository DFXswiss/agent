// Claude Code item `session.file`: one file change, drawn as Claude Code draws the call that made it
// (`parts/File.tsx`). Runs of file changes are one `file-group` item (`file-group.tsx`).
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { FileChange } from './parts/File';

function SingleFile({ item }: ChatItemProps) {
  return <FileChange item={item as TimelineItem} />;
}

export const claudeItem: ChatItem = { kind: 'session.file', Component: SingleFile };
