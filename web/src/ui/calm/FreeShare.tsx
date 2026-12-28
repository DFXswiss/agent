// The head figure of a free share (the prototype's `quota-summary`): "38.1% free" in bold with a short bar beside it whose
// fill is the free part. One look for every page that opens with what is still free: "Model availability" of Home (the
// AI subscriptions, `ModelAvailability.tsx`) and the platform's devices (`FreeCapacity.tsx`). The page formats the text
// and names what the figure stands for; without a figure it shows its own words in place of this one, never 0 %. At a
// measured 0 % the bar is empty and the figure itself is red (`freeTone`): the warning shows, and no fill claims that
// something is left.
import { TONE_TEXT } from './tone';

/** The colour of a figure of a free share: red once nothing is left. */
export const freeTone = (percent: number): string => (percent <= 0 ? TONE_TEXT.bad : TONE_TEXT.neutral);

/** The row the head figure opens: the figure, its bar and what the page says beside them (on a phone the bar below). */
export const FREE_ROW = 'flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-sm text-gray-700 md:gap-x-4';

export function FreeShare({
  text,
  percent,
  testId,
}: {
  /** The figure as the page writes it ("38.1% free"). */
  readonly text: string;
  /** The free share in percent (0-100): the width of the bar's fill. */
  readonly percent: number;
  readonly testId: string;
}) {
  const width = Math.min(100, Math.max(0, percent));
  return (
    <>
      {/* one line of 28 px on a phone, where the bar stands below it (the height C2 of ADR-796) */}
      <strong
        className={`text-[26px] font-bold leading-7 tracking-tight md:leading-8 ${freeTone(percent)}`}
        data-testid={testId}
      >
        {text}
      </strong>
      {/* the share bar of the prototype (`PROTO.shareBar`): the free part of a thin track; on a phone, where 240 px do
          not fit beside the figure, it closes the row in the full width, so the text stands beside the figure there too */}
      <span
        className="order-last inline-flex h-1.5 w-full overflow-hidden rounded bg-gray-200 md:order-none md:w-60"
        aria-hidden="true"
        data-testid={`${testId}.bar`}
      >
        <span className="bg-blue-700" style={{ width: `${width}%` }} />
      </span>
    </>
  );
}
