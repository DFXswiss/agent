// The addresses of the subscriptions as every page that names a subscription reads them (owner order of 2026-12-23,
// `core/subscriptions/addresses.ts`): `useAddressBook` reads the sealed addresses of every organization the reader
// opens once per sign-in (live events and the reader's own writes are read into the store as they come) and answers
// the address of a subscription by its ID and owner - found, still being read, or missing. `syncAddresses` is the
// write: after a load of "My subscriptions" opened the own records, the owner's browser writes the addresses its
// records lack wherever a row of them is visible to other members (`addressWrites`), and once per sign-in the address
// of its own login of the second program and, as an admin, those of its organizations' records.
import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { appStore, type Store, type StoreState } from '../../core/store';
import {
  findAddress,
  knownOrgs,
  loadAddresses,
  operatorIn,
  type OwnRecord,
  ownProgramRecord,
  readableOrgs,
  syncOwnAddresses,
  writerOf,
} from '../../core/subscriptions/addresses';
import { adminOrgIds, syncOrgAddresses } from '../../core/subscriptions/orgs';
import { opening, operatorOrgs, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import type { TasksContext } from '../../core/tasks/pull';
import { cachedSelector } from '../hooks/cachedSelector';
import { useStore } from '../hooks/useStore';
import { useAppEnvOrNull } from '../shell/context';

/** What the reader knows of the address of a subscription. */
export type Address =
  | { readonly status: 'found'; readonly email: string }
  | { readonly status: 'loading' }
  /** The read of an organization it would stand in failed: the reload repairs it. */
  | { readonly status: 'unloaded' }
  /** No trusted address: `writer` says who writes it (the repair) - `outside` for one of the operator's pool where no
   *  organization of the reader has the operator as a member, so nobody can store it -, `org` the organization of an
   *  organization's one. */
  | {
      readonly status: 'missing';
      readonly writer: 'admins' | 'person' | 'operators' | 'outside';
      readonly org: string | null;
    };

/** The address of a subscription by its record ID and its owner as the hub names it (null: the operator's pool, `SELF`:
 *  the signed-in person). */
export type AddressOf = (id: string, owner: string | null) => Address;

interface Reads {
  generation: number;
  readonly read: Set<string>;
  readonly loading: Set<string>;
  /** Organizations whose read failed in this sign-in (read again by the next `ensureAddresses`). */
  readonly failed: Set<string>;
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
      failed: new Set(),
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
    found.failed.clear();
    found.synced = false;
    found.version += 1;
  }
  return found;
}

const notify = (reads: Reads): void => {
  reads.version += 1;
  for (const listener of [...reads.listeners]) listener();
};

/** Reads the addresses of the organizations of `orgs` not read in this sign-in yet (`loadAddresses`); one whose read
 *  fails is marked failed, not read (its rows say `unloaded`), and read again by the next call. */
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
  const failed = new Set(await loadAddresses(context, wanted));
  if (context.store.generation !== generation) return;
  for (const org of wanted) {
    reads.loading.delete(org);
    if (failed.has(org)) reads.failed.add(org);
    else {
      reads.failed.delete(org);
      reads.read.add(org);
    }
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
  const records: readonly OwnRecord[] = rows.filter(
    (row) => row.source === 'record' && row.code === null && row.status !== 'unverifiable' && !opening(row),
  );
  await syncOwnAddresses(context, records, operatorOrgs(context));
  const reads = readsOf(context.store);
  if (reads.synced) return;
  reads.synced = true;
  // once a sign-in: the own login of the second program (its address from its access token; one read, `not_found`
  // without one) and the admin's organizations
  const program = await ownProgramRecord(context);
  if (program !== null) await syncOwnAddresses(context, [program], []);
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
      known: knownOrgs(state),
      // the verified platform log names who is an operator: without it a pool's address is not loaded (D8)
      platformKnown: (state.orgs.platform?.state ?? null) !== null,
      // whether the operator is a member of one of the reader's organizations: else nobody stores a pool's address
      operatorReachable: orgs.some((org) => operatorIn(state, org)),
      me: state.me.userId,
      find: (ref: string, owner: string | null) => findAddress(state, ref, owner),
    };
  },
);

/** The owner `SELF` of `AddressOf`: the signed-in person (its own login of the second program, which the summary names
 *  without an owner). */
export const SELF = 'self';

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
    return (id: string, named: string | null): Address => {
      const owner = named === SELF ? book.me : named;
      if (named === SELF && owner === null) return { status: 'loading' };
      const email = book.find(id, owner);
      if (email !== null) return { status: 'found', email };
      const writer = writerOf(owner, book.known);
      // the organizations it would stand in that the reader opens (an organization it cannot open says nothing)
      const needed = writer.kind === 'admins' ? book.orgs.filter((org) => org === writer.org) : book.orgs;
      if (needed.some((org) => reads.loading.has(org))) return { status: 'loading' };
      // a failed read is no answer: the reload repairs it (never "not stored" while it is unknown)
      if (needed.some((org) => reads.failed.has(org))) return { status: 'unloaded' };
      if (needed.some((org) => !reads.read.has(org) && env !== null)) return { status: 'loading' };
      if (writer.kind === 'operators' && !book.platformKnown) return { status: 'unloaded' };
      if (writer.kind === 'operators' && !book.operatorReachable)
        return { status: 'missing', writer: 'outside', org: null };
      return { status: 'missing', writer: writer.kind, org: writer.kind === 'admins' ? writer.org : null };
    };
    // `version` changes with every read that started or ended
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [book, version, env]);
}
