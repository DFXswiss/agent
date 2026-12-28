// The head figure of a free share (the prototype's `quota-summary`): "38.1% free" in bold with a short bar beside it whose
// fill is the free part. One look for every page that opens with what is still free: "Model availability" of Home (the
// AI subscriptions, `ModelAvailability.tsx`) and the platform's devices (`FreeCapacity.tsx`). The page formats the text
// and names what the figure stands for; without a figure it shows its own words in place of this one, never 0 %. The bar
// alone (`ShareBar`) stands in the rows below such a figure as well (`GitHubQuotaChart.tsx`).

/** The row the head figure opens: the figure, its bar and what the page says beside them. */
export const FREE_ROW = 'flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm text-gray-700';

/** The share bar of the prototype (`PROTO.shareBar`): the free part of a thin track, red once nothing is left. */
export function ShareBar({
  percent,
  width,
  testId,
}: {
  /** The free share in percent (0-100): the width of the fill. */
  readonly percent: number;
  /** The classes of the track's width. */
  readonly width: string;
  readonly testId: string;
}) {
  const free = Math.min(100, Math.max(0, percent));
  return (
    <span
      className={`inline-flex h-1.5 overflow-hidden rounded bg-gray-200 ${width}`}
      aria-hidden="true"
      data-testid={testId}
    >
      <span className={free === 0 ? 'bg-red-700' : 'bg-blue-700'} style={{ width: `${free}%` }} />
    </span>
  );
}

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
  return (
    <>
      <strong className="text-[26px] font-bold leading-8 tracking-tight text-gray-900" data-testid={testId}>
        {text}
      </strong>
      <ShareBar percent={percent} width="w-60 max-w-full" testId={`${testId}.bar`} />
    </>
  );
}
