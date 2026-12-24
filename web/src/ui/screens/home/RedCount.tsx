// The red count of a navigation entry (06-web.md section 4.0, the prototype's `.count.attn`), shared by the badges of
// the first load (`Badge.tsx`) and the lazily loaded count of Home's card "Waiting for you" (`WaitingBadge.tsx`).
import { badgeText } from '../../../core/attention/view';

/**
 * The mark of an entry whose number the hub is counting again (KEPT-COUNTS `counting`): no number, so neither an
 * earlier one nor the nothing of zero. A grey dash on the badge's pill, the dash every figure shows that is not known
 * yet (the counters, Home's tiles), never red; the counters' note (`CountingNote`) as its title and for screen readers.
 */
export function PendingCount({ phrase }: { readonly phrase: string }) {
  return (
    <span
      className="ml-1 inline-flex h-[18px] min-w-5 items-center justify-center rounded-full border border-gray-400 bg-white px-1.5 font-mono text-[11px] font-semibold leading-none text-gray-600"
      title={phrase}
      data-testid="shell.badge.attention.counting"
    >
      <span aria-hidden="true">–</span>
      <span className="sr-only">{phrase}</span>
    </span>
  );
}

/** The red count of an entry: the number, its phrase for screen readers; nothing while the number is zero. */
export function RedCount({ count, phrase }: { readonly count: number; readonly phrase: string }) {
  if (count === 0) return null;
  return (
    <span
      // the prototype's red count (`.count.attn`): 18 px high, at least 20 px wide, 11 px semibold monospace on the red
      // pill; the red is the darker one, so the white figure keeps 4.5:1
      className="ml-1 inline-flex h-[18px] min-w-5 items-center justify-center rounded-full bg-red-700 px-1.5 font-mono text-[11px] font-semibold leading-none text-white"
      data-testid="shell.badge.attention"
      data-count={count}
    >
      <span aria-hidden="true">{badgeText(count)}</span>
      <span className="sr-only">{phrase}</span>
    </span>
  );
}
