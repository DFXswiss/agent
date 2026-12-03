// The consumption figures of a task row (ADR-477 sections 4 and 7): a row of a task list ordered by one of them carries
// all six as `consumption` (`GET /v1/workgroups/{wg}/tasks?order=tokens|value|core_time|memory_peak|runtime|
// equivalent`). Integers: tokens, the comparison value in micro-USD (never money charged), CPU core milliseconds, the
// memory peak in bytes, the runtime of the sessions in milliseconds and the USD equivalent at market prices in
// micro-USD; the CPU and the memory are null when never measured (never 0). No runtime imports: the task list rows use
// it.
import { FIGURE_ORDERS } from '../tasks/filters';

export type Figure = (typeof FIGURE_ORDERS)[number];
/** The figures null stands for "never measured" in. */
export const MEASURED: readonly Figure[] = ['core_time', 'memory_peak'];
export type Figures = Readonly<Record<Exclude<Figure, 'core_time' | 'memory_peak'>, number>> & {
  readonly core_time: number | null;
  readonly memory_peak: number | null;
};

/** The `consumption` of a task row, null when absent or malformed. */
export function rowFigures(value: unknown): Figures | null {
  if (typeof value !== 'object' || value === null) return null;
  const found: Partial<Record<Figure, number | null>> = {};
  for (const name of FIGURE_ORDERS) {
    const figure = (value as Record<string, unknown>)[name];
    if (figure === null && MEASURED.includes(name)) found[name] = null;
    else if (typeof figure !== 'number' || !Number.isSafeInteger(figure) || figure < 0) return null;
    else found[name] = figure;
  }
  return found as Figures;
}
