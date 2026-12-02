// A sparkline for small screens (06-web.md section 12.1, 08-monitoring.md section 6): every series as an SVG line in
// its colour on one scale (no chart library, nothing loaded), labelled with the newest value of each; gaps break the
// line.
import { lastValue } from '../../core/monitoring/series';
import { colorOf, type ChartProps } from './types';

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

export function Sparkline(props: ChartProps & { readonly emptyLabel: string }) {
  const { series } = props.data;
  const max = props.yMax ?? sparkMax(series.map((item) => item.values));
  const label = series
    .map((item, index) => {
      const newest = lastValue(item.values);
      return `${props.labels[index]}: ${newest === null ? props.emptyLabel : props.format(newest)}`;
    })
    .join(' · ');
  return (
    <div className="flex items-center gap-2" data-testid="monitoring.chart.sparkline">
      <svg viewBox={`0 0 ${WIDTH} ${HEIGHT}`} width={WIDTH} height={HEIGHT} role="img" aria-label={label}>
        {series.map((item, index) => (
          <path key={item.metric} d={sparkPath(item.values, max)} fill="none" stroke={colorOf(index)} strokeWidth="2" />
        ))}
      </svg>
      <span className="text-sm tabular-nums">{label}</span>
    </div>
  );
}
