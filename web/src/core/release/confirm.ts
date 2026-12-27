// The checks a person confirms before they sign (ADR-1821 section 12): the first page of the checks of the release
// overview (`overview.ts`), long enough for every open check, since the confirmation names each of them. Only the list
// page of the confirmation reads it; the overview on the page of the release reads ten.
import { type Checks, checksOf, type Context, invalid, pairOf, read } from './overview';

/** The most open checks an exception names (the hub's `MAX_OPEN`); with more the hub names none of them. */
export const MOST_OPEN = 50;

/** The checks a person confirms: the first page of the checks, which begins with every open one, the worst first. */
export async function loadChecks(context: Context, wg: string, number: number): Promise<Checks> {
  const answered = await read(context, wg, number, { part: 'checks', limit: String(MOST_OPEN) });
  const { answer, head } = pairOf(answered, number);
  return answer.part === 'checks' ? { head, ...checksOf(answer) } : invalid();
}
