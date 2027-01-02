// The line at the old end of a conversation that reaches back further than the hub keeps the reads and tool records of its sessions
// (ADR-3022 point 7): their cards are gone, and the reader is told so instead of seeing nothing. The time is the hub's
// (`contents_expired_before` of the task's operations); without it there is no line.
import { useEffect } from 'react';
import { exactTime } from '../../../core/calm/time';
import { parseTime } from '../../../core/encoding/time';
import { localTimeZone } from '../../../core/i18n';
import { ensureOperations } from '../../../core/operations/load';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';

export function ExpiredNote({
  task,
  color,
}: {
  readonly task: string;
  /** The colour on another ground than the page's card (the protocol of "Claude Code"). */
  readonly color?: string;
}) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const before = useStore((state) => state.operations.expiredBefore[task] ?? null, app.store);
  useEffect(() => {
    ensureOperations(app.tasks, task).catch(() => undefined);
  }, [app, task]);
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
