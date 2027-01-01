// The one read of a release over every organization of the person (`core/release/reviews.ts`), for the section of its
// reviews, for the list page of these and for the one of the release action.
//
// - It reads on mount, on every live frame `pulls` of the person's organizations (a new release, a new head: the page
//   shows it at once), on every reconnect and when the page becomes visible again. A total the hub still counts is null in
//   the answer; the hub sends the person a frame `pulls` of its own after the count, so the number never waits for a
//   timer. Every `EVERY_MS` while visible the page reads again only while the release is known or the newest read failed:
//   a new release comes by the frame alone, so the timer never hides that one was lost.
// - A list page names the list it shows (`part`): its further pages come while scrolling (`more`), and a new read covers
//   the pages read so far, also those that came while it was on its way.
// - An older answer that arrives late never replaces a newer one, and a new frame never takes away the answer that is on
//   its way.
import { useCallback, useEffect, useRef, useState } from 'react';
import { meOrgs } from '../../core/account/session';
import { PREVIEW } from '../../core/org/pages';
import type { PullRef } from '../../core/pulls/address';
import { loadFurther, loadRelease, NO_RELEASE, type ReleaseAnswer, type ReleasePart } from '../../core/release/reviews';
import { useFreshReload } from '../hooks/useFreshReload';
import { usePullChanges } from '../hooks/usePullChanges';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

/** How often the page reads the states again while it is visible, beside the live frames: the pace of the release
 *  overview beside it. */
const EVERY_MS = 30_000;

interface ReleaseRead {
  /** Whether a read answered or failed yet. */
  readonly done: boolean;
  /** The newest answer, null after a failed read. */
  readonly answer: ReleaseAnswer | null;
  /** The last answer, also after a failed read. */
  readonly last: ReleaseAnswer | null;
}

const IDLE = { loading: false, failed: false };

/** The IDs of the person's organizations as one text, so a new profile object with the same organizations reads nothing
 *  anew; null while the page does not know them yet. */
export function useOrgIds(): string | null {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  if (profile === null) return null;
  return meOrgs(profile)
    .map((item) => item.org_id)
    .join(' ');
}

/** The release `pull` (module comment). `onAnswer` (a stable function) gets every answer that is shown; `reload` reads
 *  again and returns what it read, null after a failure. */
export function useRelease(pull: PullRef, part: ReleasePart, onAnswer?: (answer: ReleaseAnswer) => void) {
  const { app } = useAppEnv();
  const orgs = useOrgIds();
  const changes = usePullChanges(orgs);
  const [read, setRead] = useState<ReleaseRead>({ done: false, answer: null, last: null });
  const [further, setFurther] = useState(IDLE);
  const now = useRef(read);
  // the reads asked, and the one shown
  const asked = useRef(0);
  const shown = useRef(0);
  const busy = useRef(false);
  const show = useCallback((next: ReleaseRead) => {
    now.current = next;
    setRead(next);
  }, []);

  const readAgain = useCallback(
    async (timed: boolean): Promise<ReleaseAnswer | null> => {
      const { answer, last } = now.current;
      // the timer starts no read beside another, and none of a release nobody keeps
      if (orgs === null || (timed && (shown.current < asked.current || answer?.reviews.total === 0))) return null;
      asked.current += 1;
      const mine = asked.current;
      const pages = Math.ceil((last?.[part].rows.length ?? 0) / PREVIEW) + (busy.current ? 1 : 0);
      let found = orgs === '' ? NO_RELEASE : await loadRelease(app.tasks, pull, part, pages).catch(() => null);
      // a page that came meanwhile stays: the read goes on through the range shown now
      const short = (read: ReleaseAnswer) =>
        mine > shown.current &&
        read[part].nextBefore !== null &&
        read[part].rows.length < (now.current.last?.[part].rows.length ?? 0);
      while (found !== null && short(found)) found = await loadFurther(app.tasks, pull, found, part).catch(() => null);
      if (mine > shown.current) {
        shown.current = mine;
        show({ done: true, answer: found, last: found ?? now.current.last });
        if (found !== null) {
          if (!busy.current) setFurther(IDLE);
          onAnswer?.(found);
        }
      }
      return found;
    },
    [app, pull, orgs, part, onAnswer, show],
  );
  const reload = useCallback(() => readAgain(false), [readAgain]);
  const loadMore = useCallback(() => {
    const { last } = now.current;
    if (busy.current || last === null || last[part].nextBefore === null) return;
    busy.current = true;
    setFurther({ loading: true, failed: false });
    const settle = (next: ReleaseAnswer | null) => {
      busy.current = false;
      // a page that follows an answer no longer shown is left out, and so is its failure: the list asks again at its end
      const current = now.current;
      const follows = current.last === last;
      if (next !== null && follows) show({ ...current, answer: current.answer && next, last: next });
      setFurther({ loading: false, failed: next === null && follows });
    };
    loadFurther(app.tasks, pull, last, part).then(settle, () => settle(null));
  }, [app, pull, part, show]);

  // no answer for another pull request or other organizations counts any more
  useEffect(
    () => () => {
      shown.current = asked.current;
    },
    [reload],
  );
  useEffect(() => void reload(), [reload, changes]);
  useFreshReload(app.store, () => void reload(), EVERY_MS, { timed: () => void readAgain(true) });
  const hasMore = (read.last?.[part].nextBefore ?? null) !== null;
  return { ...read, reload, more: { ...further, hasMore, loadMore } };
}
