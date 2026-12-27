// The width of the value axis that charts below each other share (`ChartAxis.gutter`): their labels differ ("100 %",
// "2,2 Mrd."), so each on its own would start its plot at another x and one time would stand at two places. Every chart
// says what its own labels need and gets the widest of them; the others are laid out again when that changes.

export interface AxisGutter {
  /** The width of the value axis of `chart`, whose own labels need `width`: the widest any chart of the gutter needs.
   *  `again` lays `chart` out again, called when another one changes the width (never for `chart` itself). */
  readonly fit: (chart: object, width: number, again: () => void) => number;
  /** The width without a say of its own: a chart that has no labels yet. */
  readonly least: (width: number) => number;
  /** `chart` is gone: it needs no width any more. */
  readonly leave: (chart: object) => void;
}

export function axisGutter(): AxisGutter {
  const charts = new Map<object, { readonly width: number; readonly again: () => void }>();
  const widest = () => Math.max(0, ...[...charts.values()].map(({ width }) => width));
  /** Makes a change and lays out every chart but `chart` again when the shared width is another one after it. */
  const change = (chart: object, run: () => void): number => {
    const before = widest();
    run();
    const after = widest();
    if (after !== before) for (const [other, { again }] of [...charts]) if (other !== chart) again();
    return after;
  };
  return {
    fit: (chart, width, again) => change(chart, () => charts.set(chart, { width, again })),
    least: (width) => Math.max(width, widest()),
    leave: (chart) => void change(chart, () => charts.delete(chart)),
  };
}
