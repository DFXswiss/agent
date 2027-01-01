// The view a list page asks the hub for: its order, its search text and its filters (contracts/changes/LISTS-VIEWS.md).
// The hub applies them to the whole list by its stored values; the browser reads a part of it and orders, searches and
// counts nothing of it (KONZEPT E-101).
//
// The order and the filters stand in the address of the list's `GET`. A search text may name a person, and an older hub
// writes the whole address of a request into its log: so a search is a request of its own, `POST <list>/search` with
// the text in its signed body (`requestView`), and no address ever holds a text.
//
// A list page names its order with every read, also the list's own one, so the first answer tells whether the hub
// knows views at all. An older hub refuses an unknown parameter with `400 request_invalid` and no detail - or, where it
// took parameters before (`GET /v1/platform/fleet`), with `/sort` as the one pointer -, and a search with
// `404 not_found`; a hub that knows views names another malformed parameter, and never refuses an order a page offers.
// After such a refusal the list is read once more without a view, as before, `viewed` says so - the page then offers
// neither an order nor a search nor a filter -, and the client asks this list for none again. Only a first page is read
// again: a cursor belongs to its view. That a hub knows views is never remembered, so nothing is taken for granted of
// one that was rolled back meanwhile.
import { HubError, type SignedClient } from '../net/signedFetch';
import { type HubPage, hubPage, readHubPage } from '../org/pages';

export const NEWEST = 'newest';
export const OLDEST = 'oldest';
/** The longest search text the hub takes. */
export const TEXT_MAX = 128;

export interface HubView {
  readonly sort: typeof NEWEST | typeof OLDEST;
  /** '' for no search. */
  readonly text: string;
  /** The chosen value per filter; only ones the hub knows. */
  readonly filters: Readonly<Record<string, string>>;
}

type Client = Pick<SignedClient, 'request'>;

/** The lists (by their path) of a hub (its signed client) that were answered only without a view. */
const plain = new WeakMap<object, Set<string>>();

/** A typed search text as the hub takes it: '' for a blank one, no control character, never longer than `TEXT_MAX`. */
export const searchText = (typed: string): string =>
  Array.from(typed.replace(/\p{Cc}/gu, ' ').trim())
    .slice(0, TEXT_MAX)
    .join('');

/** Whether an answer names its next page as a view does (`agent_hub.events.views`): by a text of the hub, handed back
 *  unchanged and never read. */
export const isViewCursor = (value: unknown): value is string =>
  typeof value === 'string' && /^[A-Za-z0-9_-]{40,256}$/.test(value);

/** Whether the view leaves rows out. */
export const isNarrowed = (view: HubView): boolean => view.text !== '' || Object.keys(view.filters).length > 0;

/** The hub's answer to one page of the list `path` below `before`: with a search text its search, else its `GET` with
 *  the view's parameters, null for none (module comment). */
export function requestView(
  client: Client,
  path: string,
  view: HubView | null,
  before: string | null,
  limit: number,
): Promise<unknown> {
  const asked = { ...view?.filters, ...(view !== null && { sort: view.sort }), ...(before !== null && { before }) };
  if (view !== null && view.text !== '') {
    return client.request('POST', `${path}/search`, { body: { ...asked, q: view.text, limit } });
  }
  return client.request('GET', `${path}?${new URLSearchParams({ ...asked, limit: String(limit) }).toString()}`);
}

/** One page of a list whose rows are the array `key`; without a view also of a hub that does not page (`readHubPage`). */
export const readViewPage = async (
  client: Client,
  path: string,
  key: string,
  view: HubView | null,
  before: string | null,
  limit: number,
): Promise<HubPage> =>
  view === null
    ? readHubPage(client, path, key, before, limit)
    : hubPage(await requestView(client, path, view, before, limit), key);

/** Whether the detail of a refusal names the order and nothing else. */
function namesOrderAlone(detail: unknown): boolean {
  const pointers = (detail as { readonly pointers?: unknown } | null)?.pointers;
  return Array.isArray(pointers) && pointers.length === 1 && pointers[0] === '/sort';
}

/** An older hub's refusal of a parameter or of a search it does not know (module comment). */
const refusesViews = (error: unknown, view: Pick<HubView, 'text'>): boolean =>
  error instanceof HubError &&
  ((error.code === 'request_invalid' && (error.detail === null || namesOrderAlone(error.detail))) ||
    (error.code === 'not_found' && view.text !== ''));

/**
 * One page of the list `path` below `before` with the view (module comment); `path` names the list, also one part of
 * an address that answers several. `read` asks for it with the view given,
 * null for a read without one; it must pass the hub's refusal on. Without a `view` (the ten newest of another page)
 * nothing is asked for and nothing said.
 */
export async function readViewed<T extends object, V extends Pick<HubView, 'text'> = HubView>(
  client: Client,
  path: string,
  view: V | undefined,
  before: string | null,
  read: (view: V | null) => Promise<T>,
): Promise<T & { readonly viewed?: boolean }> {
  if (view === undefined) return read(null);
  if (!plain.get(client)?.has(path)) {
    try {
      return { ...(await read(view)), viewed: true };
    } catch (error) {
      if (!refusesViews(error, view) || before !== null) throw error;
    }
  }
  const page = await read(null);
  // only now: a list that is not there at all, or not for this reader, is refused either way
  plain.set(client, (plain.get(client) ?? new Set<string>()).add(path));
  return { ...page, viewed: false };
}
