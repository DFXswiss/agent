// Chat item `session.hook` (06-web.md section 5.2). The chat shows only `deny` decisions (`core/chat/timeline.ts`), as
// a muted row "Blocked: <tool> (<reason>)". The full view of the tab "Claude Code" (ADR-105 addendum) shows every
// hook decision: "Hook <event> <tool>: <decision> (<reason>)", and the summary of the routine calls the guest counts
// instead of journaling them one by one (ADR-086 section 3) as "Hooks: <n> routine calls allowed (<tool> <n>, …)".
import { formatNumber } from '../../core/i18n';
import { isRecord } from '../../core/registry';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { EventTime } from '../task-tabs/chat/EventTime';

const field = (body: Record<string, unknown>, name: string): string | null =>
  typeof body[name] === 'string' ? (body[name] as string) : null;

/** The positive integers of `value` (an object of counts), in key order. */
function counts(value: unknown): [string, number][] {
  if (!isRecord(value)) return [];
  return Object.entries(value).filter((entry): entry is [string, number] => typeof entry[1] === 'number');
}

function Hook({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t, locale } = useI18n();
  const record = isRecord(body) ? body : {};
  const decision = field(record, 'decision');
  const reason = field(record, 'reason');
  const tool = field(record, 'tool');
  let text: string;
  if (field(record, 'event') === 'summary') {
    const total = counts(record.counts).reduce((sum, [, count]) => sum + count, 0);
    const tools = counts(record.tools)
      .map(([name, count]) => `${name} ${formatNumber(count, locale)}`)
      .join(', ');
    text = t(tools === '' ? 'task.chat.hook.summary' : 'task.chat.hook.summary.tools', {
      count: formatNumber(total, locale),
      tools,
    });
  } else if (decision === 'deny') {
    const name = tool ?? t('task.chat.hook.tool.unknown');
    text =
      reason === null
        ? t('task.chat.hook.blocked', { tool: name })
        : t('task.chat.hook.blocked.reason', { tool: name, reason });
  } else {
    const named = [field(record, 'event') ?? '', tool ?? ''].filter((part) => part !== '').join(' ');
    const event = named === '' ? t('task.chat.hook.tool.unknown') : named;
    const suffix = reason === null ? '' : ` (${reason})`;
    text = t('task.chat.hook.decision', { event, decision: decision ?? 'none' }) + suffix;
  }
  return (
    <p className="text-sm text-gray-500" data-testid="chat.hook" data-decision={decision ?? 'none'}>
      {text} <EventTime at={at} />
    </p>
  );
}

export const chatItem: ChatItem = { kind: 'session.hook', Component: Hook };
