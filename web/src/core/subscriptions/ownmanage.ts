// Every own subscription of the user of both providers as "Manage subscriptions" shows it while it is read (06-web.md
// section 8.2): the one list of `loadSubscriptions` (`core/credentials/subscriptions.ts`), handed on in parts.
//
// - Every row is handed on as soon as it is read (`Reading.onPart`), and a failure stays where it is: a listed record
//   that cannot be read is its row's (`unchecked`), and when the list or the keys cannot be read, the rows shown before
//   stay and the list says that it is not whole (`failed`).
// - The landing page reads the first ones alone (`first`): at most ten in the hub's order, what waits for a person
//   first, with the hub's numbers of all of them. One whose card has an open form (`open`) and which they no longer name
//   is read again by its ID and stands last. The list page reads every one, most room first.
// - The hub lists a subscription once its first measurement has an outcome (ADR-1892 section 6d), and one whose record
//   names no address and for which the hub holds none is in no list (section 6e).
// - No part is whole before the read has ended, also when the list is read again: the rows shown before stay, but
//   nobody knows yet whether they still hold. A row whose read failed before loses that failure until its next answer.
// - What the own login of the second provider needs an older hub says later than the list (`needIn` of `onelist.ts`):
//   once every record is read the list is whole without it (the one exception to the line before). Until then that row
//   keeps the verdict of the read before for the same version of its record (`keptNeed`) and has none without one, and
//   once the page is left (`live`) nobody asks for it.
import {
  type FirstNumbers,
  loadFirstSubscriptions,
  loadSubscriptions,
  NO_FORMS,
  type OpenForms,
  type Subscription,
} from '../credentials/subscriptions';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';

/** One read of a list that is handed on in parts. */
export interface Reading<T> {
  /** What the page shows from an earlier read, null at the first one. */
  readonly shown: T | null;
  /** `whole`: the list is all there and the page states its numbers, although the read goes on (module comment). */
  readonly onPart: (part: T, whole?: boolean) => void;
  /** Whether the page still waits for this read: false once it is left or reads again. */
  readonly live: () => boolean;
  /** When this read was started (`Subscription.readAt`). */
  readonly readAt?: number;
}

export interface OwnManaged {
  /** The own subscriptions, most room first; the first ones alone in the hub's order. */
  readonly items: readonly Subscription[];
  /** Only for the first ones: the hub's numbers of all, once it named them. */
  readonly numbers?: FirstNumbers;
  /** Whether `items` are all the read asked for, as the last read found them: false while a read runs, the first one or
   *  a further one (module comment), and after a failure. */
  readonly whole: boolean;
  /** Why the list could not be read, null without a failure. */
  readonly failed: string | null;
}

/** Whether the read of `item` failed. A record whose author no log names yet was read: reading it again does not bring
 *  the log; and so was one whose need alone is not known (`needCode`). */
const failedRead = (item: Subscription): boolean =>
  item.status === 'unchecked' && item.code !== null && item.code !== 'author_not_writer';

/** Why a listed subscription of `found` could not be read, null when none failed so far. */
export const unreadCode = (found: Pick<OwnManaged, 'items'>): string | null =>
  found.items.find(failedRead)?.code ?? null;

const ONCE: Reading<OwnManaged> = { shown: null, onPart: () => undefined, live: () => true };

/** Every own subscription of both providers (module comment), most room first, or with `first` the first ones and those
 *  with an open form (`open`); `unauthorized` without an identity. */
export async function loadOwnManaged(
  context: RequestsContext,
  { shown, onPart, live, readAt }: Reading<OwnManaged> = ONCE,
  first = false,
  open: OpenForms = NO_FORMS,
): Promise<OwnManaged> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  // a row whose read failed before is read again: its failure is over until the next answer
  let items: readonly Subscription[] = (shown?.items ?? []).map((item) =>
    failedRead(item) ? { ...item, code: null } : item,
  );
  let numbers = shown?.numbers;
  const now = (whole: boolean, failed: string | null): OwnManaged => ({
    items,
    whole,
    failed,
    ...(numbers !== undefined && { numbers }),
  });
  const part = (whole = false) => onPart(now(whole, null), whole);
  const onRows = (rows: readonly Subscription[], all: boolean) => {
    items = rows;
    part(all);
  };
  // the failure of the read before is over
  if (shown !== null) part();
  try {
    items = first
      ? await loadFirstSubscriptions(context, (found) => void (numbers = found), onRows, items, live, open, readAt)
      : await loadSubscriptions(context, onRows, items, live, readAt);
    return now(true, null);
  } catch (error) {
    return now(false, requestErrorCode(error));
  }
}
