// Chat item `pr.fix_instruction` (ADR-1088 section 10): the one line that agent.dfx.swiss sent the instruction "fix
// merge conflicts" as priority 1 and why - the pull request, its head and the base branch at its tip (`core/chat/
// fixInstruction.ts`). A body that does not follow the contract is a neutral row with a code, never content.
import { fixInstructionParts, parseFixInstruction, PR_FIX_INSTRUCTION } from '../../core/chat/fixInstruction';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';
import { Invalid } from './workvm.run';
import '../../core/i18n/lazy/pulls';

function Line({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t } = useI18n();
  const instruction = parseFixInstruction(body);
  if (instruction === null) return <Invalid />;
  return (
    <p
      className="flex flex-wrap items-center gap-x-2 rounded-lg border border-gray-200 p-4 text-sm"
      data-testid="chat.fix-instruction"
      data-order={instruction.order_id}
    >
      <span className="break-words" data-testid="chat.fix-instruction.text">
        {t('pulls.fix-instruction.line', fixInstructionParts(instruction))}
      </span>
      <EventTime at={at} />
    </p>
  );
}

export const chatItem: ChatItem = { kind: PR_FIX_INSTRUCTION, Component: Line };
