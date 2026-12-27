// The router's history (06-web.md section 2.4, ADR-2813): the browser's address carries the unique name of an
// organization, the app only ever sees its ID. This is the one place that translates between the two
// (`core/org/unique-name.ts`), so every `/o/${org}` of the app stays as it is:
//
// - `location` and `listen` (what the router reads: the start, back and forward) say the ID for a current or former
//   name; a name read before `GET /v1/me` was answered stays, and the shell resolves it (`shell/layout.tsx`).
// - `push`, `replace` and `createHref` (what the browser shows, and the `href` of every `Link`) say the current name.
// - `encodeLocation` and `createURL` keep the ID: the router takes its own locations from them.
//
// `settleAddress` brings an address already shown up to date in place, when the names become known or change.
import { createBrowserHistory, type History, type Location, type To } from '@remix-run/router';
import { inward, outward, type Profile } from '../core/org/unique-name';

/**
 * The shown address with the current name of its org: the same history entry with the same state, query and fragment
 * (the browser's own, `/invite` takes its fragment off without the router); nothing when it is right already.
 */
export function settleAddress(profile: Profile): void {
  const { pathname, search, hash } = window.location;
  const shown = outward(profile, pathname);
  if (shown !== pathname) window.history.replaceState(window.history.state, '', shown + search + hash);
}

/** The browser's history with the names of `profile()`, read anew at every use. */
export function createNamedHistory(profile: () => Profile): History {
  const history = createBrowserHistory();
  const inside = (location: Location): Location => ({ ...location, pathname: inward(profile(), location.pathname) });
  const outside = (to: To): To => {
    if (typeof to === 'string') return outward(profile(), to);
    return to.pathname === undefined ? to : { ...to, pathname: outward(profile(), to.pathname) };
  };
  return {
    get action() {
      return history.action;
    },
    get location() {
      return inside(history.location);
    },
    createHref: (to) => history.createHref(outside(to)),
    createURL: (to) => history.createURL(to),
    encodeLocation: (to) => history.encodeLocation(to),
    push: (to, state) => history.push(outside(to), state),
    replace: (to, state) => history.replace(outside(to), state),
    go: (delta) => history.go(delta),
    listen: (listener) =>
      history.listen((update) => {
        // an entry from before the name was set, changed or removed
        settleAddress(profile());
        listener({ ...update, location: inside(update.location) });
      }),
  };
}
