// Has GitHub itself say whose account the person connected (ADR-3819), one check at a time and only where the hub needs
// it: for a pull request of a repository it does not keep, and for the rollout of a release that was merged on GitHub. The
// number in the person's record proves nothing. `proveAccount` chooses the central executor that asks: the hub's preferred
// one, or the next online one while the keys of that one are not confirmed.
//
// The account is the person's, not an organization's: every section of the page that needs the proof waits for the one
// check that runs, however many organizations it shows. Only the running check is shared: what came of it is kept
// nowhere but in the sections that waited for it, and they read the hub again. A page opened anew asks anew.
import { useEffect, useRef, useState } from 'react';
import { type Place, proveAccount } from '../../core/personacts/acts';
import { useAppEnv } from '../shell/context';

interface Page {
  /** The sections on the page that may need the proof. */
  sections: number;
  /** The check that runs now; null once it ended, whatever came of it. */
  running: Promise<boolean> | null;
}
const pages = new WeakMap<object, Page>();

function pageOf(app: object): Page {
  const page = pages.get(app) ?? { sections: 0, running: null };
  pages.set(app, page);
  return page;
}

/** The check of the page that runs, else a new one. */
function check(page: Page, start: () => Promise<boolean>): Promise<boolean> {
  if (page.running !== null) return page.running;
  const made = start().finally(() => {
    if (page.running === made) page.running = null;
  });
  page.running = made;
  return made;
}

/** Starts the proof while `needed`, or waits for the one that runs on the page, and calls `onProven` after it; true once
 *  it came to nothing. `place` as in `proveAccount`. */
export function useProof(needed: boolean, place: Place | null, onProven: () => void): boolean {
  const { app } = useAppEnv();
  const tried = useRef(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const page = pageOf(app);
    page.sections += 1;
    return () => {
      page.sections -= 1;
      if (page.sections === 0) page.running = null;
    };
  }, [app]);
  useEffect(() => {
    if (!needed || tried.current) return;
    tried.current = true;
    check(pageOf(app), () => proveAccount(app.tasks, place)).then(
      (proven) => (proven ? onProven() : setFailed(true)),
      () => setFailed(true),
    );
  }, [app, needed, place, onProven]);
  return failed && needed;
}
