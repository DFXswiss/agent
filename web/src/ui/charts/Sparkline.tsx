// A sparkline for small screens (06-web.md section 12.1, 08-monitoring.md section 6): every series as an SVG line in
// its colour on one scale (no chart library, nothing loaded), labelled with the newest value of each; gaps break the
// line. With a preview (`ChartPreview`, ADR-091 section 3d) the points lie on one time axis: the measured part solid up
// to the line "now", the foreseen part dashed as steps on the preview's background; the label stays the newest measured
// value (the milestones below the chart and the data table name the preview).
import { type ChartData, lastValue } from '../../core/monitoring/series';
import { measuredData } from './preview';
import { colorOf, type ChartPreview, type ChartProps, NOW_STROKE, PREVIEW_FILL } from './types';

const WIDTH = 120;
const HEIGHT = 32;

/** The top of the scale of `series`: the largest value (at least 1 when all are 0 or missing). */
export const sparkMax = (series: readonly (readonly (number | null)[])[]): number =>
  Math.max(0, ...series.flatMap((values) => values.map((value) => value ?? 0))) || 1;

/** SVG path segments of `values` scaled into the sparkline box (top `max`, default their own largest value); a null
 *  value starts a new segment. */
export function sparkPath(values: readonly (number | null)[], max = sparkMax([values])): string {
  const step = values.length > 1 ? WIDTH / (values.length - 1) : 0;
  let path = '';
  let open = false;
  values.forEach((value, index) => {
    if (value === null) {
      open = false;
      return;
    }
    const x = (index * step).toFixed(1);
    const y = (HEIGHT - (value / max) * HEIGHT).toFixed(1);
    path += `${open ? 'L' : 'M'}${x} ${y} `;
    open = true;
  });
  return path.trim();
}

/**
 * The paths of a sparkline with a preview (`ChartPreview`, ADR-091 section 3d) on one time axis from the first to the
 * last point: per series the measured part up to now (a null value starts a new segment) and the foreseen part from now
 * on as steps (a value holds until the next point), and the x of now.
 */
export function sparkAhead(
  data: ChartData,
  preview: ChartPreview,
  max: number,
): { readonly now: number; readonly measured: string[]; readonly foreseen: string[] } {
  const first = data.x[0]!;
  const span = data.x.at(-1)! - first;
  const px = (seconds: number) => (((seconds - first) / span) * WIDTH).toFixed(1);
  const py = (value: number) => (HEIGHT - (value / max) * HEIGHT).toFixed(1);
  const part = (values: readonly (number | null)[], inPart: (seconds: number) => boolean, step: boolean) => {
    let path = '';
    let open = false;
    values.forEach((value, index) => {
      const seconds = data.x[index]!;
      if (!inPart(seconds)) return;
      if (value === null) {
        open = false;
        return;
      }
      path += open
        ? step
          ? `H${px(seconds)} V${py(value)} `
          : `L${px(seconds)} ${py(value)} `
        : `M${px(seconds)} ${py(value)} `;
      open = true;
    });
    return path.trim();
  };
  return {
    now: Number(px(preview.from)),
    measured: data.series.map((item) => part(item.values, (seconds) => seconds <= preview.from, false)),
    foreseen: data.series.map((item) => part(item.values, (seconds) => seconds >= preview.from, true)),
  };
}

export function Sparkline(props: ChartProps & { readonly emptyLabel: string }) {
  const { series } = props.data;
  const max = props.yMax ?? sparkMax(series.map((item) => item.values));
  // labelled with the newest measured value of each line, never a foreseen one
  const label = measuredData(props.data, props.preview)
    .series.map((item, index) => {
      const newest = lastValue(item.values);
      return `${props.labels[index]}: ${newest === null ? props.emptyLabel : props.format(newest)}`;
    })
    .join(' · ');
  const ahead = props.preview === undefined ? null : sparkAhead(props.data, props.preview, max);
  return (
    <div className="flex items-center gap-2" data-testid="monitoring.chart.sparkline">
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width={WIDTH} height={HEIGHT} role="img" aria-label={label}>
        {ahead === null
          ? series.map((item, index) => (
              <path
                key={item.metric}
                d={sparkPath(item.values, max)}
                fill="none"
                stroke={colorOf(index)}
                strokeWidth="2"
              />
            ))
          : [
              <rect key="ahead" x={ahead.now} y={0} width={WIDTH - ahead.now} height={HEIGHT} fill={PREVIEW_FILL} />,
              ...series.flatMap((item, index) => [
                <path
                  key={item.metric}
                  d={ahead.measured[index]}
                  fill="none"
                  stroke={colorOf(index)}
                  strokeWidth="2"
                />,
                <path
                  key={`${item.metric}:ahead`}
                  d={ahead.foreseen[index]}
                  fill="none"
                  stroke={colorOf(index)}
                  strokeWidth="2"
                  strokeDasharray="4 3"
                  data-part="preview"
                />,
              ]),
              <line key="now" x1={ahead.now} x2={ahead.now} y1={0} y2={HEIGHT} stroke={NOW_STROKE} />,
            ]}
      </svg>
      <span className="text-sm tabular-nums">{label}</span>
    </div>
  );
}
