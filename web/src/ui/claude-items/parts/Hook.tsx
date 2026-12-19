// Hook decisions in the tab "Claude Code" (reference Claude Code 2.1.330). A denial is what Claude Code shows below a
// run of tool calls: `⎿  1 action not run · permission denied` and `│ Reason: PreToolUse:Grep hook error: <reason>`.
// Every other decision and the summaries of the routine calls (ADR-086 section 3) are the platform's own: the detailed
// transcript (Ctrl+O) shows them as dim `⎿` lines with their time; the tab Chat shows only the denials.
import { logTime } from '../../../core/calm/time';
import { formatNumber, localTimeZone } from '../../../core/i18n';
import { isRecord } from '../../../core/registry';
import type { TimelineItem } from '../../../core/chat/timeline';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { Branch } from '../../task-tabs/terminal/look';
import { CLAUDE } from '../../task-tabs/terminal/theme';
import { plural } from './common';
import '../../../core/i18n/lazy/claude';

const field = (body: unknown, name: string): string | null =>
  isRecord(body) && typeof body[name] === 'string' ? (body[name] as string) : null;

/** The positive counts of `value` (an object of counts), in key order. */
function counts(value: unknown): [string, number][] {
  if (!isRecord(value)) return [];
  return Object.entries(value).filter((entry): entry is [string, number] => typeof entry[1] === 'number');
}

export const isDenial = (item: TimelineItem): boolean =>
  item.kind === 'session.hook' && field(item.body, 'decision') === 'deny';

/** "PreToolUse:Grep" (Claude Code's name of a hook call), or what of it is known. */
function useHookName(): (body: unknown) => string {
  const { t } = useI18n();
  return (body) => {
    const named = [field(body, 'event'), field(body, 'tool')].filter((part) => part !== null).join(':');
    return named === '' ? t('task.chat.hook.tool.unknown') : named;
  };
}

/** The denials of a run as Claude Code shows them (module comment). */
export function Denied({ items }: { readonly items: readonly TimelineItem[] }) {
  const { t, locale } = useI18n();
  const hookName = useHookName();
  if (items.length === 0) return null;
  return (
    <div data-testid="claude.denied">
      <Branch color={CLAUDE.inactive}>
        {t(`claude.denied.${plural(locale, items.length)}`, { count: formatNumber(items.length, locale) })}
      </Branch>
      {items.map((item) => {
        const reason = field(item.body, 'reason');
        const hook = hookName(item.body);
        return (
          <Branch key={item.key} first={false} color={CLAUDE.inactive} testId="claude.denied.reason">
            <span aria-hidden="true">{'│ '}</span>
            <span data-decision="deny" data-testid="chat.hook">
              {reason === null ? t('claude.denied.reason.none', { hook }) : t('claude.denied.reason', { hook, reason })}
            </span>
          </Branch>
        );
      })}
    </div>
  );
}

/** One hook decision or routine summary as a dim line of the detailed transcript, with its time. */
export function HookLine({ item }: { readonly item: TimelineItem }) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const hookName = useHookName();
  const { body } = item;
  let text: string;
  if (field(body, 'event') === 'summary') {
    const record = body as Record<string, unknown>;
    const total = counts(record.counts).reduce((sum, [, count]) => sum + count, 0);
    const tools = counts(record.tools)
      .map(([name, count]) => `${name} ${formatNumber(count, locale)}`)
      .join(', ');
    text = t(tools === '' ? 'task.chat.hook.summary' : 'task.chat.hook.summary.tools', {
      count: formatNumber(total, locale),
      tools,
    });
  } else {
    const reason = field(body, 'reason');
    text =
      t('claude.hook.decision', { hook: hookName(body), decision: field(body, 'decision') ?? 'none' }) +
      (reason === null ? '' : ` (${reason})`);
  }
  const time = item.at === 0 ? '' : ` · ${logTime(item.at, { locale, timeZone: localTimeZone(), now })}`;
  return (
    <Branch color={CLAUDE.inactive} testId="claude.hook">
      <span data-decision={field(body, 'decision') ?? 'none'} data-testid="chat.hook">
        {text}
      </span>
      {time}
    </Branch>
  );
}
