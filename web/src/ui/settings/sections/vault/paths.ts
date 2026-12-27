// The addresses of the settings section "Agent vault" (06-web.md section 8.5).
import { addressWith } from '../../../../core/calm/query';
import { type Collection, collectionKey } from '../../../../core/vault/items';

/** The vault's page and, with `?collection=` or `?all`, the full list of a collection. */
export const ALL_PATH = '/settings/connections/vault';
/** The address key of the collection on that list. */
export const COLLECTION_KEY = 'collection';
/** The full list of one collection. */
export const collectionPath = (collection: Pick<Collection, 'scope' | 'scopeId'>): string =>
  addressWith(ALL_PATH, { [COLLECTION_KEY]: collectionKey(collection) });
/** Every workgroup that may use one item (`?item=<id>`). */
export const WORKGROUPS_PATH = '/settings/connections/vault/workgroups';
