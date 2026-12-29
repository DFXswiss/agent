// What a person confirms before they sign (ADR-1821 section 12), whole: the first page of the checks of the release
// overview (`overview.ts`) names every open check and every condition of the person's own act. Only the page of the
// approval reads it; the overview on the page of the release reads ten.
import {
  type Checks,
  checksOf,
  conditionsTotal,
  type Context,
  invalid,
  loadOverview,
  ownOf,
  pairOf,
  read,
  type ShownOverview,
} from './overview';

/** The most open checks an exception names (the hub's `MAX_OPEN`); with more the hub names none of them. */
export const MOST_OPEN = 50;

/** The first page of the checks with at most `limit` rows, and the head it is of. */
async function checksPage(context: Context, wg: string, number: number, limit: number) {
  const page = pairOf(await read(context, wg, number, { part: 'checks', limit: String(limit) }), number);
  return page.answer.part === 'checks' ? page : invalid();
}

/** The checks a person confirms: the first page of the checks, which begins with every open one, the worst first. */
export async function loadChecks(context: Context, wg: string, number: number): Promise<Checks> {
  const { answer, head } = await checksPage(context, wg, number, MOST_OPEN);
  return { head, ...checksOf(answer) };
}

/** The overview a person signs with: with more conditions of their own act than it lists, that act is read once more
 *  with all of them, of the same head; an answer for another head is none. */
export async function loadSigned(context: Context, wg: string, number: number, limit: number): Promise<ShownOverview> {
  const overview = await loadOverview(context, wg, number, limit);
  const { own } = overview;
  if (own === null || conditionsTotal(own) === own.conditions.length) return overview;
  const { answer, head } = await checksPage(context, wg, number, 1);
  return head === overview.head ? { ...overview, own: ownOf(answer.own) } : invalid();
}
