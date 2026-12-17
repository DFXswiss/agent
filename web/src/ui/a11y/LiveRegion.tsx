// A visually hidden polite live region (06-web.md section 12.3): screen readers announce changes of its text (connection
// state, expiry of a device code) without interrupting.
export interface LiveRegionProps {
  readonly text: string;
  readonly testId?: string;
  /**
   * The event the text belongs to (the drag and drop's steps, a field's write): each event's text stands in a node of
   * its own, keyed by the round, so the same text said again replaces the node and is said again; round 0 says nothing.
   * Without it the region says its text whenever the text changes.
   */
  readonly round?: number;
}

export function LiveRegion({ text, testId, round }: LiveRegionProps) {
  return (
    <p className="sr-only" aria-live="polite" aria-atomic="true" data-testid={testId}>
      {round === undefined ? text : round > 0 && <span key={round}>{text}</span>}
    </p>
  );
}
