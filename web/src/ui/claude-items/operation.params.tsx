// Claude Code item `operation.params` (06-web.md section 5.2): the operation the session requested, in the form of a
// tool call (`parts/Operation.tsx`); a body that does not name its operation is a dim line with the code, never
// content. The detailed transcript (Ctrl+O) puts the time above it.
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { hasOperation, useOperationItem } from '../chat-items/operation.params';
import { useI18n } from '../i18n';
import { ClaudeLine, Meta } from '../task-tabs/terminal/look';
import { ClaudeOperation } from './parts/Operation';

/** A verified body that does not name its operation (06-web.md section 1). */
export function ClaudeMalformed() {
  const { t } = useI18n();
  return (
    <ClaudeLine dim testId="chat.operation.invalid">
      {t('task.chat.unverifiable', { code: 'params_invalid' })}
    </ClaudeLine>
  );
}

function Params({ item }: ChatItemProps) {
  const timeline = item as TimelineItem;
  const found = useOperationItem(timeline);
  if (!hasOperation(timeline)) return <ClaudeMalformed />;
  if (found === null) return null;
  return (
    <div data-testid="chat.operation">
      <Meta at={timeline.at} who={null} />
      <ClaudeOperation org={found.org} wg={found.wg} task={found.task} operation={found.operation} />
    </div>
  );
}

export const claudeItem: ChatItem = { kind: 'operation.params', Component: Params };
