// The colours of the cost types in the stacked course (ADR-1010, 06-web.md section 9.3): a stacked chart must tell
// every type apart, and the six computed types are more than the four series the other charts cycle. So the course
// names its own series tokens, the chart series tokens of the theme (`theme/tokens.ts`, 06-web.md section 12.3a) with a
// light and a dark value - `chart-series-1` to `chart-series-6`, never a token of a status family, which stands for a
// status - each distinct from the others in both themes (`tests/ui/costs/palette.test.tsx`). The light values are those
// of the tokens, for a stylesheet that names none.
import type { SeriesToken } from '../../charts/types';

/** Tokens, vCPU, memory, disk, Mac, egress: in the order of `COMPUTED_TYPES`. */
export const COMPUTED_PALETTE: readonly SeriesToken[] = [
  { name: 'chart-series-1', light: '#1d4ed8' },
  { name: 'chart-series-2', light: '#b45309' },
  { name: 'chart-series-3', light: '#047857' },
  { name: 'chart-series-4', light: '#7c3aed' },
  { name: 'chart-series-5', light: '#0e7490' },
  { name: 'chart-series-6', light: '#be185d' },
];

/** Tokens, runtime: in the order of `REAL_TYPES` (the tokens in the colour of the computed tokens). */
export const REAL_PALETTE: readonly SeriesToken[] = COMPUTED_PALETTE.slice(0, 2);
