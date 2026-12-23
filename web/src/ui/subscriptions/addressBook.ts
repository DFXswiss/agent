// The addresses of the subscriptions as every page that names a subscription reads them (owner order of 2026-12-23,
// `core/subscriptions/addresses.ts`): `useAddressBook` reads the sealed addresses of every organization the reader
// opens once per sign-in (live events and the reader's own writes are read into the store as they come) and answers
// the address of a subscription by its ID and owner - found, still being read, or missing. `syncAddresses` is the
// write: after a load of "My subscriptions" opened the own records, the owner's browser writes the addresses its
// shared records lack, and an admin's browser those of its organizations' records (once per sign-in).
import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { appStore, type Store, type StoreState } from '../../core/store';
import {
  findAddress,
  loadAddresses,
  readableOrgs,
  syncOwnAddresses,
  writerOf,
} from '../../core/subscriptions/addresses';
import { adminOrgIds, syncOrgAddresses } from '../../core/subscriptions/orgs';
import { operatorOrgs, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import type { TasksContext } from '../../core/tasks/pull';
import { cachedSelector } from '../hooks/cachedSelector';
import { useStore } from '../hooks/useStore';
import { useAppEnvOrNull } from '../shell/context';

/** What the reader knows of the address of a subscription. */
export type Address =
  | { readonly status: 'found'; readonly email: string }
  | { readonly status: 'loading' }
  /** No trusted address: `writer` says who writes it (the repair), `org` the organization of an organization's one. */
  | { readonly status: 'missing'; readonly writer: 'admins' | 'person' | 'operators'; readonly org: string | null };

/** The address of a subscription by its record ID and its owner as the hub names it (null: the operator's pool). */
export type AddressOf = (id: string, owner: string | null) => Address;

interface Reads {
  generation: number;
  readonly read: Set<string>;
  readonly loading: Set<string>;
  readonly listeners: Set<() => void>;
  version: number;
  /** Whether this sign-in's admin writes ran (`syncAddresses`). */
  synced: boolean;
}

const registry = new WeakMap<Store, Reads>();

function readsOf(store: Store): Reads {
  let found = registry.get(store);
  if (found === undefined) {
    found = {
      generation: store.generation,
      read: new Set(),
      loading: new Set(),
      listeners: new Set(),
      version: 0,
      synced: false,
    };
    registry.set(store, found);
  }
  if (found.generation !== store.generation) {
    found.generation = store.generation;
    found.read.clear();
    found.loading.clear();
    found.synced = false;
    found.version += 1;
  }
  return found;
}

const notify = (reads: Reads): void => {
  reads.version += 1;
  for (const listener of [...reads.listeners]) listener();
};

/** Reads the addresses of the organizations of `orgs` not read in this sign-in yet (`loadAddresses`). */
export async function ensureAddresses(context: TasksContext, orgs: readonly string[]): Promise<void> {
  const reads = readsOf(context.store);
  const generation = context.store.generation;
  const wanted = orgs.filter((org) => !reads.read.has(org) && !reads.loading.has(org));
  if (wanted.length === 0) {
    // a read another page started: wait until it ended
    const pending = orgs.filter((org) => reads.loading.has(org));
    if (pending.length > 0)
      await new Promise<void>((done) => {
        const check = () => {
          if (!pending.some((org) => reads.loading.has(org))) {
            reads.listeners.delete(check);
            done();
          }
        };
        reads.listeners.add(check);
      });
    return;
  }
  for (const org of wanted) reads.loading.add(org);
  notify(reads);
  await loadAddresses(context, wanted);
  if (context.store.generation !== generation) return;
  for (const org of wanted) {
    reads.loading.delete(org);
    reads.read.add(org);
  }
  notify(reads);
}

/**
 * The writes after a load of "My subscriptions" opened `rows` (module comment): the owner's shared records always (only
 * missing or changed addresses are written), the admin's organizations once per sign-in. Failures leave the address
 * missing, which its rows say with the way to repair it.
 */
export async function syncAddresses(context: TasksContext, rows: readonly SubscriptionRow[]): Promise<void> {
  const orgs = readableOrgs(context.store.getState());
  await ensureAddresses(context, orgs);
  const records = rows.filter((row) => row.source === 'record' && row.code === null && row.status !== 'unverifiable');
  await syncOwnAddresses(context, records, operatorOrgs(context));
  const reads = readsOf(context.store);
  if (reads.synced) return;
  reads.synced = true;
  const admin = adminOrgIds(context.store.getState()).filter((org) => orgs.includes(org));
  await Promise.all(admin.map((org) => syncOrgAddresses(context, org).catch(() => 0)));
}

/** A finder of addresses over the store's events and logs (recomputed only when they changed). */
const bookSelector = cachedSelector(
  (state: StoreState) => [state.events, state.orgs, state.me],
  (state: StoreState) => {
    const orgs = readableOrgs(state);
    return {
      orgs,
      find: (ref: string, owner: string | null) => findAddress(state, ref, owner),
    };
  },
);

/** The addresses as a page reads them (module comment): `address(id, owner)` of a subscription by its record ID and
 *  its owner as the hub names it (null: the operator's pool). */
export function useAddressBook(): AddressOf {
  const env = useAppEnvOrNull();
  const store = env?.app.store ?? appStore;
  const book = useStore(bookSelector, store);
  const key = book.orgs.join(' ');
  useEffect(() => {
    if (env !== null && key !== '') void ensureAddresses(env.app.tasks, key.split(' '));
  }, [env, key]);
  const reads = readsOf(store);
  const version = useSyncExternalStore(
    (listener) => {
      reads.listeners.add(listener);
      return () => reads.listeners.delete(listener);
    },
    () => reads.version,
  );
  return useMemo(() => {
    return (id: string, owner: string | null): Address => {
      const email = book.find(id, owner);
      if (email !== null) return { status: 'found', email };
      const writer = writerOf(owner, book.orgs);
      const needed = writer.kind === 'admins' ? [writer.org] : book.orgs;
      if (needed.some((org) => reads.loading.has(org) || (!reads.read.has(org) && env !== null))) {
        return { status: 'loading' };
      }
      return { status: 'missing', writer: writer.kind, org: writer.kind === 'admins' ? writer.org : null };
    };
    // `version` changes with every read that started or ended
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [book, version, env]);
}
