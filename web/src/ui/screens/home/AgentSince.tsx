// Since when a task is in the state its attention record names, for people (C7): a relative time or a duration in the
// words of the hub's `since_kind`. The entries of the situation view and the card "Agent" of a task show the same line.
import { relativeTime } from '../../../core/calm/time';
import { parseTime } from '../../../core/encoding/time';
import { localTimeZone } from '../../../core/i18n';
import type { AttentionRow } from '../../../core/store/slices/attention';
import { useI18n } from '../../i18n';
import { durationLabel } from '../tasks/TaskItem';

export function AgentSince({
  attention,
  now,
  testId,
}: {
  readonly attention: Pick<AttentionRow, 'since' | 'since_kind'>;
  readonly now: number;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const since = parseTime(attention.since);
  const kind = attention.since_kind;
  return (
    <span className="text-gray-700" data-testid={testId}>
      {kind === 'done' || kind === 'none'
        ? t(`attention.since.${kind}`, { time: relativeTime(since, { locale, timeZone: localTimeZone(), now }) })
        : t(`attention.since.${kind}`, { duration: durationLabel(locale, now - since) })}
    </span>
  );
}
