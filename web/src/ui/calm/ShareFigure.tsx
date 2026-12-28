// The large figure of a free share ("38,1 % frei") with its share bar, the look of the prototype's `quota-summary`: at
// the top left of "Model availability" and of the section "GitHub quota". The caller gives the text in its own words;
// the share comes from the hub.

/** The figure in bold and its bar, two items of the caller's row. */
export function ShareFigure({
  percent,
  text,
  testId,
}: {
  /** The free share in percent (0 … 100). */
  readonly percent: number;
  readonly text: string;
  readonly testId: string;
}) {
  return (
    <>
      <strong className="text-[26px] font-bold leading-8 tracking-tight text-gray-900" data-testid={testId}>
        {text}
      </strong>
      <ShareBar percent={percent} />
    </>
  );
}

/** The share bar of the prototype (`PROTO.shareBar`): the free part of a thin track, its width the share. */
export function ShareBar({
  percent,
  fill = false,
}: {
  readonly percent: number;
  /** As wide as its cell (the bar of a row) instead of the width beside the large figure. */
  readonly fill?: boolean;
}) {
  const width = Math.min(100, Math.max(0, percent));
  return (
    <span
      className={`inline-flex h-1.5 ${fill ? 'w-full' : 'w-60'} max-w-full overflow-hidden rounded bg-gray-200`}
      aria-hidden="true"
    >
      <span className={width === 0 ? 'bg-red-700' : 'bg-blue-700'} style={{ width: `${width}%` }} />
    </span>
  );
}
