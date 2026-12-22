// The plain words of an attention reason with its time (ADR-081 section 5): `quota_wait`, `quota_choice` and
// `model_retry` (FIX-02, 2026-12-11) name the `wait_until` they continue at, `github_wait` (HOT-52) the one it is
// checked again at (ADR-1051 addendum of 2026-12-21); every other reason the words of `reasonKey`. Only the situation view (a lazily
// loaded screen) needs it, so it stays out of the first load.
import { parseTime } from '../encoding/time';
import type { Params } from '../i18n/catalog';
import { formatClock, type TimeOptions } from '../i18n/format';
import type { AttentionRow, Category } from '../store/slices/attention';
import { REASONS, reasonKey } from './view';

/** The reasons whose text names a time (ADR-081 section 5): when the task continues by itself, for `github_wait`
 *  when it is checked again (ADR-1051 addendum of 2026-12-21). */
export const TIMED_REASONS: ReadonlySet<string> = new Set(['quota_wait', 'quota_choice', 'github_wait', 'model_retry']);

/**
 * The message key and parameters of a reason's plain words: a timed reason of its own category with a known
 * `wait_until` names that time (`attention.reason.<reason>.at`), otherwise the words of `reasonKey`.
 */
export function reasonText(
  category: Category,
  row: Pick<AttentionRow, 'reason' | 'wait_until'>,
  options: TimeOptions,
): { readonly key: string; readonly params: Params } {
  const key = reasonKey(category, row.reason);
  const until = row.wait_until ?? null;
  if (until === null || !TIMED_REASONS.has(row.reason) || !REASONS[category].includes(row.reason)) {
    return { key, params: {} };
  }
  return { key: `${key}.at`, params: { time: formatClock(parseTime(until), options) } };
}
