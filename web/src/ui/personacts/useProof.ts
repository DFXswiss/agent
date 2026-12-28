// Has GitHub itself say whose account the person connected (ADR-3819), once per page and only where the hub needs it:
// for a pull request of a repository it does not keep, and for the rollout of a release that was merged on GitHub. The
// number in the person's record proves nothing (`proveAccount`).
import { useEffect, useRef, useState } from 'react';
import { type Place, proveAccount } from '../../core/personacts/acts';
import { useAppEnv } from '../shell/context';

/** Starts the proof while `needed` and calls `onProven` after it; true once it came to nothing. */
export function useProof(needed: boolean, place: Place, onProven: () => void): boolean {
  const { app } = useAppEnv();
  const tried = useRef(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!needed || tried.current) return;
    tried.current = true;
    proveAccount(app.tasks, place).then(
      (proven) => (proven ? onProven() : setFailed(true)),
      () => setFailed(true),
    );
  }, [app, needed, place, onProven]);
  return failed && needed;
}
