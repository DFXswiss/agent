// Every own subscription of the user of both providers as "Manage subscriptions" shows it while it is read (06-web.md
// section 8.2): the one list of `loadSubscriptions` (`core/credentials/subscriptions.ts`), handed on in parts.
//
// - Every row is handed on as soon as it is read (`Reading.onPart`), and a failure stays where it is: a listed record
//   that cannot be read is its row's (`unchecked`), and when the list or the keys cannot be read, the rows shown before
//   stay and the list says that it is not whole (`failed`).
// - What the own login of the second provider needs an older hub says later than the list (`needIn` of `onelist.ts`): the
//   list is whole without it, that row has no verdict until then, and once the page is left (`live`) nobody asks for it.
import { loadSubscriptions, type Subscription } from '../credentials/subscriptions';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';

/** One read of a list that is handed on in parts. */
export interface Reading<T> {
  /** What the page shows from an earlier read, null at the first one. */
  readonly shown: T | null;
  readonly onPart: (part: T) => void;
  /** Whether the page still waits for this read: false once it is left or reads again. */
  readonly live: () => boolean;
}

export interface OwnManaged {
  /** The own subscriptions, most room first. */
  readonly items: readonly Subscription[];
  /** Whether `items` are all of them: false while the first read runs and after a failure. */
  readonly whole: boolean;
  /** Why the list could not be read, null without a failure. */
  readonly failed: string | null;
}

/** Why a listed subscription of `found` could not be read, null when every one was. A record whose author no log names
 *  yet was read: reading it again does not bring the log; and so was one whose need alone is not known (`needCode`). */
export const unreadCode = (found: OwnManaged): string | null =>
  found.items.find((item) => item.status === 'unchecked' && item.code !== null && item.code !== 'author_not_writer')
    ?.code ?? null;

const ONCE: Reading<OwnManaged> = { shown: null, onPart: () => undefined, live: () => true };

/** Every own subscription of both providers (module comment), most room first; `unauthorized` without an identity. */
export async function loadOwnManaged(
  context: RequestsContext,
  { shown, onPart, live }: Reading<OwnManaged> = ONCE,
): Promise<OwnManaged> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const whole = shown?.whole === true;
  let items: readonly Subscription[] = shown?.items ?? [];
  // the failure of the read before is over
  if (shown !== null) onPart({ items, whole, failed: null });
  try {
    items = await loadSubscriptions(
      context,
      (rows, all) => {
        items = rows;
        onPart({ items, whole: whole || all, failed: null });
      },
      items,
      live,
    );
    return { items, whole: true, failed: null };
  } catch (error) {
    return { items, whole: false, failed: requestErrorCode(error) };
  }
}
