// The LOCAL BUILD marker of `npm run local` (docs/platform/runbooks/local-development-and-tests.md section 4). Only
// the local server delivers it (local/proxy.ts adds it to the page); no build contains it. It also reloads the page
// after each rebuild of the working copy.
export const BADGE_TEXT = 'LOCAL BUILD · production hub';

/** Adds the marker to `doc`'s body and returns it. */
export function mountBadge(doc) {
  const badge = doc.createElement('div');
  badge.className = 'agent-local-build';
  badge.setAttribute('role', 'status');
  badge.textContent = BADGE_TEXT;
  doc.body.append(badge);
  return badge;
}

/** Calls `reload` when the local server reports a new build on `source` (an EventSource of `/__local/events`). */
export function reloadOnRebuild(source, reload) {
  source.addEventListener('rebuilt', () => reload());
}

mountBadge(document);
reloadOnRebuild(new EventSource('/__local/events'), () => location.reload());
