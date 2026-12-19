// An event time of a log (the chat, its items) as the design writes a time (the prototype's `PROTO.time`: monospace,
// 12 px, the tertiary text colour): absolute local `HH:MM:SS`, prefixed with the date when it is not today, never
// milliseconds (06-web.md sections 12.3c C7 and 12.4); the exact date and time to the second as its tooltip. `at` 0
// means the item has no usable time: nothing is shown. Memoized, with the time zone and the formats resolved once
// (HOT-05: a long chat renders thousands of times).
import { memo } from 'react';
import { exactTime, logTime } from '../../../core/calm/time';
import { localTimeZone } from '../../../core/i18n';
import { useNow } from '../../countdown/useNow';
import { TIME } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';

export const EventTime = memo(function EventTime({ at }: { readonly at: number }) {
  const { locale } = useI18n();
  const now = useNow(false);
  if (at === 0) return null;
  const options = { locale, timeZone: localTimeZone(), now };
  return (
    <time
      className={TIME}
      dateTime={new Date(at).toISOString()}
      title={exactTime(at, options)}
      data-testid="chat.item.time"
    >
      {logTime(at, options)}
    </time>
  );
});
