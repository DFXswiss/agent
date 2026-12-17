// The typed stand-in of the signed-in app (`AppSession`, core/account/session.ts) for parts rendered under test. A test
// gives only the members its part uses, each with the type `AppSession` gives it, so the typecheck flags a stand-in
// whose member no longer fits; `MEMBERS` names every member of `AppSession`, so a member it gains, drops or renames
// fails the typecheck here. A member the test did not give throws when the part reads it, with its name, instead of
// leaving `undefined` behind.
import type { AppSession } from '../../src/core/account/session';

/**
 * The shape of a member's value a test gives: a function or a plain value as `AppSession` types it; an object (the
 * store, the signed client, the tasks context) with the public members the part uses, each typed as there (a class
 * value without its `#` fields, which an object of a test can never carry).
 */
type Shape<T> = T extends (...args: never[]) => unknown ? T : T extends object ? { readonly [K in keyof T]?: T[K] } : T;

/** The members a test gives its stand-in, each typed as `AppSession` types it. */
export type AppParts = { readonly [K in keyof AppSession]?: Shape<AppSession[K]> };

/** The keys of `P`, each one `AppSession` does not have as `never`. */
type KnownKeys<P> = { readonly [K in keyof P]: K extends keyof AppSession ? unknown : never };

/** Every public member of `AppSession` (a new, dropped or renamed member fails the typecheck here). */
const MEMBERS = {
  store: true,
  anon: true,
  client: true,
  config: true,
  rootKey: true,
  prefs: true,
  fetch: true,
  credentialId: true,
  userId: true,
  staysSignedIn: true,
  restore: true,
  begin: true,
  notePrf: true,
  loadMe: true,
  unlock: true,
  noteRemembered: true,
  renewIfDue: true,
  uploadPasskeySlot: true,
  recoveryBundle: true,
  installOrg: true,
  landingOrg: true,
  rememberOrg: true,
  activate: true,
  show: true,
  shownOrg: true,
  browserWatches: true,
  watchMonitoring: true,
  browser: true,
  tasks: true,
  saveLocale: true,
  saveTheme: true,
  signOut: true,
} as const satisfies Record<keyof AppSession, true>;

/** The stand-in made of each `parts` object. */
const standIns = new WeakMap<object, AppSession>();

/**
 * The stand-in of `AppSession` with the members of `parts`, each read from `parts` on every access (a getter of
 * `parts` stays a getter); reading any other member throws with its name. `P` only carries the keys of `parts`, so a key
 * `AppSession` does not have fails the typecheck also in a stand-in held in a variable (and so does the index signature
 * of a `Record<string, unknown>`, which would let every member through unchecked), while the members themselves are
 * checked against `AppParts` alone, where an object literal of a member still may only name that member's keys.
 * The same `parts` object gives the same stand-in, so a part rendered again with it sees the same app, as with the one
 * `AppSession` of the page (a part that reloads when its app changes would otherwise reload on every render).
 */
export function appStandIn<P>(parts: AppParts & KnownKeys<P>): AppSession {
  const known = standIns.get(parts);
  if (known !== undefined) return known;
  const app: Record<string, unknown> = {};
  for (const member of Object.keys(MEMBERS) as (keyof AppSession)[]) {
    if (member in parts) {
      Object.defineProperty(app, member, { get: () => parts[member], enumerable: true });
      continue;
    }
    Object.defineProperty(app, member, {
      get() {
        throw new Error(`the app stand-in has no ${member}: give it to appStandIn`);
      },
    });
  }
  // the one cast: an object can never carry the `#` fields of the class; every member above is typed
  const standIn = app as unknown as AppSession;
  standIns.set(parts, standIn);
  return standIn;
}
