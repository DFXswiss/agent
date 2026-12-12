// The colours of the cost types in the stacked course (ADR-1010, 06-web.md section 9.3): a stacked chart must tell
// every type apart, and the six computed types are more than the four chart tokens. So the course names its own
// series tokens, all existing theme tokens (`theme/tokens.ts`, 06-web.md section 12.3a) with a light and a dark value:
// the four chart tokens, then the strong danger line (red) and the subtle text (grey), each distinct from the others
// in both themes (`tests/ui/costs/palette.test.ts`). The light values are those of the tokens, for a stylesheet that
// names none.
import type { SeriesToken } from '../../charts/types';

/** Tokens, vCPU, memory, disk, Mac, egress: in the order of `COMPUTED_TYPES`. */
export const COMPUTED_PALETTE: readonly SeriesToken[] = [
  { name: 'chart-series-1', light: '#1d4ed8' },
  { name: 'chart-series-2', light: '#b45309' },
  { name: 'chart-series-3', light: '#047857' },
  { name: 'chart-series-4', light: '#7c3aed' },
  // `border-red-700` of the base
  { name: 'danger-border-strong', light: '#b91c1c' },
  // `text-gray-500` of the base
  { name: 'text-subtle', light: '#5f6b7a' },
];

/** Tokens, runtime: in the order of `REAL_TYPES` (the tokens in the colour of the computed tokens). */
export const REAL_PALETTE: readonly SeriesToken[] = COMPUTED_PALETTE.slice(0, 2);
