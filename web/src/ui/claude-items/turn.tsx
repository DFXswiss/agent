// Claude Code item `turn` (client kind, `core/chat/claude.ts` `turns`; reference Claude Code 2.1.330): the dim line
// after a finished turn, "✻ Worked for 12s · done 21:22" – from the turn's start to the end of the session's own last
// work in it, and the local time of that end in the reader's short time format (Claude Code: "9:22 PM").
import { duration, type TurnBody } from '../../core/chat/claude';
import type { TimelineItem } from '../../core/chat/timeline';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { ClaudeLine } from '../task-tabs/terminal/look';

function Turn({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t, locale } = useI18n();
  const time = new Intl.DateTimeFormat(locale, { hour: 'numeric', minute: '2-digit' }).format(at);
  return (
    <ClaudeLine dim testId="claude.turn">
      <span aria-hidden="true">{'✻ '}</span>
      {t('claude.turn', { duration: duration((body as TurnBody).ms), time })}
    </ClaudeLine>
  );
}

export const claudeItem: ChatItem = { kind: 'turn', Component: Turn };
