// A whiteboard time relative to now ("5 min. ago", "yesterday"), as the DFX Work design shows times in lists, with the
// exact local time as its title (06-web.md section 12.4; the time zone is resolved once per page load). `at` 0 means no
// usable time: nothing is shown.
import { exactTime, relativeTime } from '../../core/calm/time';
import { localTimeZone } from '../../core/i18n';
import { useNow } from '../countdown/useNow';
import { useI18n } from '../i18n';

export function Time({ at, testId }: { readonly at: number; readonly testId: string }) {
  const { locale } = useI18n();
  const now = useNow(false);
  if (at === 0) return null;
  const options = { locale, timeZone: localTimeZone(), now };
  return (
    <time
      className="text-xs text-gray-500"
      dateTime={new Date(at).toISOString()}
      title={exactTime(at, options)}
      data-testid={testId}
    >
      {relativeTime(at, options)}
    </time>
  );
}
