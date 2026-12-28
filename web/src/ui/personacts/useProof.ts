// Has GitHub itself say whose account the person connected (ADR-3819), once per page and only where the hub needs it:
// for a pull request of a repository it does not keep, and for the rollout of a release that was merged on GitHub. The
// number in the person's record proves nothing (`proveAccount`).
//
// The account is the person's, not an organization's: every section of the page that needs the proof waits for the same
// one, however many organizations it shows. It is forgotten when the last of them is gone, so a page opened anew asks
// anew.
import { useEffect, useRef, useState } from 'react';
import { type Place, proveAccount } from '../../core/personacts/acts';
import { useAppEnv } from '../shell/context';

interface Page {
  /** The sections on the page that may need the proof. */
  sections: number;
  proof: Promise<boolean> | null;
}
const pages = new WeakMap<object, Page>();

function pageOf(app: object): Page {
  const page = pages.get(app) ?? { sections: 0, proof: null };
  pages.set(app, page);
  return page;
}

/** Starts the proof while `needed`, or waits for the one the page started, and calls `onProven` after it; true once it
 *  came to nothing. */
export function useProof(needed: boolean, place: Place, onProven: () => void): boolean {
  const { app } = useAppEnv();
  const tried = useRef(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const page = pageOf(app);
    page.sections += 1;
    return () => {
      page.sections -= 1;
      if (page.sections === 0) page.proof = null;
    };
  }, [app]);
  useEffect(() => {
    if (!needed || tried.current) return;
    tried.current = true;
    const page = pageOf(app);
    page.proof ??= proveAccount(app.tasks, place);
    page.proof.then(
      (proven) => (proven ? onProven() : setFailed(true)),
      () => setFailed(true),
    );
  }, [app, needed, place, onProven]);
  return failed && needed;
}
