// Claude Code item `turn` (client kind, `core/chat/claude.ts` `turns`; reference Claude Code 2.1.330): the dim line
// after a finished turn, "✻ Worked for 12s · done 21:22" – from the turn's start to the end of the session's own last
// work in it, and the time of day of that end in the reader's zone, with the date when it is not today (`formatClock`;
// Claude Code: "9:22 PM").
import { duration, type TurnBody } from '../../core/chat/claude';
import { formatClock, localTimeZone } from '../../core/i18n';
import type { TimelineItem } from '../../core/chat/timeline';
import { useNow } from '../countdown/useNow';
import type { ChatItem, ChatItemProps } from '../registries/chat-items';
import { useI18n } from '../i18n';
import { ClaudeLine } from '../task-tabs/terminal/look';
import '../../core/i18n/lazy/claude';

function Turn({ item }: ChatItemProps) {
  const { at, body } = item as TimelineItem;
  const { t, locale } = useI18n();
  const now = useNow(false);
  const time = formatClock(at, { locale, timeZone: localTimeZone(), now });
  return (
    <ClaudeLine dim testId="claude.turn">
      <span aria-hidden="true">{'✻ '}</span>
      {t('claude.turn', { duration: duration((body as TurnBody).ms), time })}
    </ClaudeLine>
  );
}

export const claudeItem: ChatItem = { kind: 'turn', Component: Turn };
