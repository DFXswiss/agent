// Which routes need an unlocked identity (06-web.md section 2.4: every route with a right other than `anon`), and the
// sign-in target that brings the user back. `next` only ever names a path of this origin.
const PROTECTED = [
  /^\/o\//,
  /^\/settings(\/|$)/,
  /^\/subscriptions(\/|$)/,
  /^\/notifications(\/|$)/,
  /^\/platform\//,
  /^\/support(\/|$)/,
  // the community and the full list of its muted users: only the unlocked browser opens the messages and their names
  /^\/community(\/|$)/,
  // the hosted orchestrator (ADR-320): the unlocked identity is its approval, an expired sign-in signs in again
  /^\/orchestrator(\/|$)/,
  // the monitors of the tasks the user reads (ADR-940 P4, right `user`): a locked browser signs in first
  /^\/monitors(\/|$)/,
  // the GitHub-shaped deep link of a pull request (PR-DEEP-LINK): only the unlocked browser can compute its tags; any
  // spelling of the first segment, as the router matches it without case
  /^\/github\//i,
  // the approval page of a production deploy request (ADR-849 section 7): signed in, and only the unlocked browser
  // opens the target with the workgroup key; every spelling of the first segment, as the router matches it without case
  /^\/deploy\//i,
];

export function needsUnlock(pathname: string): boolean {
  return PROTECTED.some((pattern) => pattern.test(pathname));
}

/**
 * `/login?next=<path>` for the current location. The fragment of the location (`hash`: the search text of a full list,
 * `#q=…`, which holds sealed names and must never reach the hub – ADR-796, D-796-4; an anchor of a page) is carried
 * as the fragment of the login address, which a browser never sends, and never inside `next`, which is part of the
 * query; `afterSignIn` puts it back.
 */
export function loginTarget(pathname: string, search: string, hash = ''): string {
  return `/login?next=${encodeURIComponent(pathname + search)}${hash}`;
}

/** The `next` of a sign-in if it is a local path (`/x`, never `//host` or a URL), else null. */
export function safeNext(value: string | null): string | null {
  return value !== null && /^\/(?![/\\])/.test(value) ? value : null;
}

/**
 * Where a sign-in leads: the safe `next` with the fragment the login address carried for it (`loginTarget`), or
 * `start` without a usable `next` – the fragment belongs to the page that was asked for, never to the start page. A
 * `next` that names a fragment itself keeps its own.
 */
export function afterSignIn(next: string | null, hash: string, start: string): string {
  const path = safeNext(next);
  if (path === null) return start;
  return path.includes('#') ? path : `${path}${hash}`;
}
