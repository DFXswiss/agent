// The live progress of a merge request (contracts/changes/HUB-MERGE-REQUESTS.md, "Live progress"): the view reads the
// request again from the hub - never from GitHub - while it waits or runs, every `FOLLOW_MS`, and only while the page
// is visible; an ended request is read no more. A read that fails keeps the last answer and is tried again at the next
// tick, so a short outage of the hub shows as "could not be read" and never as a state the hub did not send.
import { isLive, type MergeRequest } from './model';

/** The time between two reads of a live request. */
export const FOLLOW_MS = 5000;
/** The time between two reads of an open pull request without a live request, the net for a lost live frame: a changed
 *  condition arrives with the frame `pulls` (`MergeRequestSection.tsx`). */
export const WATCH_MS = 30_000;

/** In how many milliseconds the view reads `request` again, or null: never for an ended one or a hidden page. */
export function nextReadIn(request: Pick<MergeRequest, 'state'> | null, visible: boolean): number | null {
  if (request === null || !visible || !isLive(request)) return null;
  return FOLLOW_MS;
}
