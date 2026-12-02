// The consumption figures of a task row (ADR-477 sections 4 and 7): a row of a task list ordered by one of them carries
// all six as `consumption` (`GET /v1/workgroups/{wg}/tasks?order=tokens|value|core_time|memory_peak|runtime|
// equivalent`). Integers: tokens, the comparison value in micro-USD (never money charged), CPU core milliseconds, the
// memory peak in bytes, the runtime of the sessions in milliseconds and the USD equivalent at market prices in
// micro-USD. No runtime imports: the task list rows use it.
import { FIGURE_ORDERS } from '../tasks/filters';

export type Figure = (typeof FIGURE_ORDERS)[number];
export type Figures = Readonly<Record<Figure, number>>;

/** The `consumption` of a task row, null when absent or malformed. */
export function rowFigures(value: unknown): Figures | null {
  if (typeof value !== 'object' || value === null) return null;
  const found: Partial<Record<Figure, number>> = {};
  for (const name of FIGURE_ORDERS) {
    const figure = (value as Record<string, unknown>)[name];
    if (typeof figure !== 'number' || !Number.isSafeInteger(figure) || figure < 0) return null;
    found[name] = figure;
  }
  return found as Figures;
}
