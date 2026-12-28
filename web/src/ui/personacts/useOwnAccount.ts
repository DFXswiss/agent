// Whether the person connected a GitHub account of their own (ADR-3726): what an act in their name needs, and never what
// a release needs (ADR-1821 section 7). The hub keeps the number of an account and its right, but not whose it is; that
// says only the person's sealed record, read once when the page needs it (`ownAccount`).
import { useEffect, useState } from 'react';
import { ownAccount } from '../../core/personacts/acts';
import { useAppEnv } from '../shell/context';

export interface OwnAccount {
  /** False when the person connected none, or the one kept for them belongs to the operator. */
  readonly connected: boolean;
  /** Its number, null for none and for a record that does not open here: that one says nothing against the person, and
   *  whose right the hub knows stays unsaid. */
  readonly id: number | null;
}

/** Null while unknown and while `on` is false. */
export function useOwnAccount(on: boolean): OwnAccount | null {
  const { app } = useAppEnv();
  const [found, setFound] = useState<OwnAccount | null>(null);
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    ownAccount(app.tasks).then(
      (id) => live && setFound({ connected: id !== null, id }),
      () => live && setFound({ connected: true, id: null }),
    );
    return () => {
      live = false;
    };
  }, [app, on]);
  return on ? found : null;
}
