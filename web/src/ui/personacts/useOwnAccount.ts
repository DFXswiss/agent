// Whether the person connected a GitHub account of their own (ADR-3726): what an act in their name needs, and never what
// a release needs (ADR-1821 section 7). The hub keeps the number of an account and its right, but not whose it is; that
// says only the person's sealed record, read once when the page needs it (`readAccount`).
import { useEffect, useState } from 'react';
import { readAccount } from '../../core/personacts/acts';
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
    readAccount(app.tasks).then(
      (account) => live && setFound({ connected: account !== null, id: account?.id ?? null }),
      () => live && setFound({ connected: true, id: null }),
    );
    return () => {
      live = false;
    };
  }, [app, on]);
  return on ? found : null;
}
