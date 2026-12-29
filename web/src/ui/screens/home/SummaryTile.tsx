// A tile of the start page (06-web.md section 4.0, ADR-3861; the tile of the DFX Work design's organization card): a
// word and the hub's number, as a whole the link to the page that lists what the number counts. The start page shows no
// single entry, so every count on it is such a tile. A number that is not known (not read yet, its read failed, the hub
// counts again) is a dash, never a zero; what the page says about it stands beside the tiles.
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { useI18n } from '../../i18n';

export interface SummaryTileProps {
  readonly label: string;
  /** The mark before the word (the ring of a task state). */
  readonly mark?: ReactNode;
  /** The hub's number, null while it is not known. */
  readonly count: number | null;
  /** The number in words, where the hub counts only up to a bound ("over 10,000"). */
  readonly text?: string | undefined;
  /** The list page of what is counted. */
  readonly to: string;
  readonly testId: string;
}

export function SummaryTile({ label, mark, count, text, to, testId }: SummaryTileProps) {
  const { locale } = useI18n();
  return (
    <Link
      className="grid min-h-11 min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg border border-gray-200 bg-white px-4 py-2 text-left hover:border-gray-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-24 md:grid-cols-1 md:grid-rows-[auto_1fr] md:items-stretch md:p-4"
      to={to}
      data-testid={testId}
      data-count={count ?? ''}
    >
      <span className="flex min-w-0 items-start gap-2 text-xs leading-4 text-gray-600 md:min-h-8">
        {mark}
        <span className="min-w-0">{label}</span>
      </span>{' '}
      <span
        className={`font-bold tabular-nums tracking-tight text-xl md:self-end md:text-[32px] md:leading-none ${
          count === 0 || count === null ? 'text-gray-500' : 'text-gray-900'
        }`}
      >
        {count === null ? '–' : (text ?? formatNumber(count, locale))}
      </span>
    </Link>
  );
}
