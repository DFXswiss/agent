// The line at the old end of a conversation that reaches back further than the hub keeps the reads and tool records of
// its sessions (ADR-3022 points 3 and 7): their cards are gone, and the reader is told so instead of seeing nothing. The
// time is the hub's (`contents_expired_before` of the answer about the task or the session); without it there is no line.
import { exactTime } from '../../../core/calm/time';
import { parseTime } from '../../../core/encoding/time';
import { localTimeZone } from '../../../core/i18n';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

export function ExpiredNote({
  of,
  color,
}: {
  /** The ID of the task or session whose conversation stands above. */
  readonly of: string;
  /** The colour on another ground than the page's card (the protocol of "Claude Code"). */
  readonly color?: string;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const before = useStore((state) => state.operations.expiredBefore[of] ?? null, app.store);
  if (before === null) return null;
  const time = exactTime(parseTime(before), { locale, timeZone: localTimeZone() });
  return (
    <p
      className={`py-3 text-xs ${color === undefined ? 'text-gray-500' : ''}`}
      style={{ color }}
      data-testid="chat.expired"
    >
      {t('task.chat.expired', { time })}
    </p>
  );
}
