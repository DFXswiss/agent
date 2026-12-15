// Claude Code item `pr.fix_instruction` (ADR-1088 section 10): the line that agent.dfx.swiss sent the instruction "fix
// merge conflicts" as priority 1 and why, as one dim `●` line in the form Claude Code gives a system note. A body that
// does not follow the contract is a dim line with the code. The detailed transcript (Ctrl+O) puts the time above it.
import { fixInstructionParts, parseFixInstruction, PR_FIX_INSTRUCTION } from '../../core/chat/fixInstruction';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { Bullet, Meta } from '../task-tabs/terminal/look';
import { CLAUDE } from '../task-tabs/terminal/theme';
import { ClaudeInvalid } from './workvm.run';
import '../../core/i18n/lazy/pulls';

function Line({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t } = useI18n();
  const instruction = parseFixInstruction(body);
  if (instruction === null) return <ClaudeInvalid />;
  return (
    <div data-testid="chat.fix-instruction" data-order={instruction.order_id}>
      <Meta at={at} who={null} />
      <Bullet color={CLAUDE.inactive}>
        <span data-testid="chat.fix-instruction.text">
          {t('pulls.fix-instruction.line', fixInstructionParts(instruction))}
        </span>
      </Bullet>
    </div>
  );
}

export const claudeItem: ChatItem = { kind: PR_FIX_INSTRUCTION, Component: Line };
