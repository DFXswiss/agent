// The sliding window of the dashboard's grouped list and of its table (ADR-086 section 1, 06-web.md section 5.1):
// every loaded row is counted, at most `size` of them are rendered at a time. "Previous" and "Next" move the window by a
// whole window over the entries in the order shown – a task in several groups (by label) is one entry per group, so a
// window never holds more than `size` rows. The window stays inside the entries when they become fewer (a filter, a
// collapsed group): it moves back to the last whole window.
import { useState } from 'react';
import { formatNumber } from '../../../core/i18n';
import { useI18n } from '../../i18n';
import '../../../core/i18n/lazy/ticketing';

/** Where the window lies: entries `first` up to (not including) `end` of `total`; null moves are at an end. */
export interface RowWindow {
  readonly first: number;
  readonly end: number;
  readonly total: number;
  readonly previous: (() => void) | null;
  readonly next: (() => void) | null;
}

/** The window of `total` entries, `size` at a time (module comment). */
export function useRowWindow(total: number, size: number): RowWindow {
  const [start, setStart] = useState(0);
  const last = total === 0 ? 0 : Math.floor((total - 1) / size) * size;
  const first = Math.min(start, last);
  // the window moved back stays there (state derived during render): when the entries become more again (a group
  // expanded, a filter cleared) it does not jump forward to where it was before
  if (first !== start) setStart(first);
  const end = Math.min(total, first + size);
  return {
    first,
    end,
    total,
    previous: first > 0 ? () => setStart(first - size) : null,
    next: end < total ? () => setStart(first + size) : null,
  };
}

const BUTTON = 'min-h-11 rounded border border-gray-300 px-3 text-sm';

/** "Rows 201–400 of 650" with "Previous" and "Next" (`<testId>.window`, `.previous`, `.next`); nothing while all fit. */
export function RowWindowNav({
  at,
  size,
  testId,
}: {
  readonly at: RowWindow;
  readonly size: number;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  if (at.previous === null && at.next === null) return null;
  const count = (value: number) => formatNumber(value, locale);
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm text-gray-700">
      <span data-testid={`${testId}.window`}>
        {t('ticketing.window.rows', { from: count(at.first + 1), to: count(at.end), total: count(at.total) })}
      </span>
      {at.previous !== null && (
        <button type="button" className={BUTTON} onClick={at.previous} data-testid={`${testId}.previous`}>
          {t('ticketing.window.previous', { count: count(size) })}
        </button>
      )}
      {at.next !== null && (
        <button type="button" className={BUTTON} onClick={at.next} data-testid={`${testId}.next`}>
          {t('ticketing.window.next', { count: count(Math.min(size, at.total - at.end)) })}
        </button>
      )}
    </div>
  );
}
