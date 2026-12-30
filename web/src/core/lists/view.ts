// The view a list page asks the hub for: its order, its search text and its filters (contracts/changes/LISTS-VIEWS.md).
// The hub applies them to the whole list by its stored values; the browser reads a part of it and orders, searches and
// counts nothing of it (KONZEPT E-101).
//
// A list page names its order with every read, also the list's own one, so the first answer tells whether the hub
// knows views at all. An older hub refuses an unknown parameter with `400 request_invalid` and no detail; a hub that
// knows them names the malformed parameter. After such a refusal the list is read once more without a view, as before,
// `viewed` says so - the page then offers neither an order nor a search nor a filter -, and the client asks this list
// for none again. Only a first page is read again: a cursor belongs to its view.
//
// An older hub writes the whole query of a request into its log, and a search text may name a person. So a text goes
// out only after an answer of this hub showed that it knows views of this list: until then - the page of a saved search
// was opened - the list is asked for its order alone first (`knowsViews`), and that answer shows no row.
import { HubError, type SignedClient } from '../net/signedFetch';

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

/** The parameters of a view in a request. */
export type ViewParams = Readonly<Record<string, string>>;

/** Whether a hub (its signed client) knows views of a list (by its path); absent: no answer showed it yet. */
const known = new WeakMap<object, Map<string, boolean>>();

const learn = (client: object, path: string, knows: boolean) => {
  const lists = known.get(client) ?? new Map<string, boolean>();
  known.set(client, lists.set(path, knows));
};

/** A typed search text as the hub takes it: '' for a blank one, no control character, never longer than `TEXT_MAX`. */
export const searchText = (typed: string): string =>
  Array.from(typed.replace(/\p{Cc}/gu, ' ').trim())
    .slice(0, TEXT_MAX)
    .join('');

/** Whether the view leaves rows out. */
export const isNarrowed = (view: HubView): boolean => view.text !== '' || Object.keys(view.filters).length > 0;

const paramsOf = (view: HubView): ViewParams => ({
  ...view.filters,
  sort: view.sort,
  ...(view.text !== '' && { q: view.text }),
});

/** An older hub's refusal of a parameter it does not know (module comment). */
const refusesViews = (error: unknown): boolean =>
  error instanceof HubError && error.code === 'request_invalid' && error.detail === null;

/** Asks for the order alone, without the search text. A hub that refuses a value by its name, such as the cursor of the
 *  search, knows views; the refusal of an older one is thrown. */
async function knowsViews(view: HubView, read: (params: ViewParams) => Promise<unknown>): Promise<void> {
  try {
    await read({ sort: view.sort });
  } catch (error) {
    if (!(error instanceof HubError && error.code === 'request_invalid') || refusesViews(error)) throw error;
  }
}

/**
 * One page of the list `path` below `before` with the view (module comment). `read` asks for it with the parameters
 * given, null for a read without a view; it must pass the hub's refusal on. Without a `view` (the ten newest of
 * another page) nothing is asked for and nothing said.
 */
export async function readViewed<T extends object>(
  client: Pick<SignedClient, 'request'>,
  path: string,
  view: HubView | undefined,
  before: string | null,
  read: (params: ViewParams | null) => Promise<T>,
): Promise<T & { readonly viewed?: boolean }> {
  if (view === undefined) return read(null);
  const knows = known.get(client)?.get(path);
  if (knows !== false) {
    try {
      if (view.text !== '' && knows === undefined) {
        await knowsViews(view, read);
        learn(client, path, true);
      }
      const page = await read(paramsOf(view));
      learn(client, path, true);
      return { ...page, viewed: true };
    } catch (error) {
      if (!refusesViews(error) || before !== null) throw error;
      learn(client, path, false);
    }
  }
  return { ...(await read(null)), viewed: false };
}
