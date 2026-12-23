// One stored secret shown on the person's explicit request (the shared reveal of the vault's `VaultReveal` and of the
// organization's KAS login, `OrgKas.tsx`). The value lives only in the component's state: it is never stored, logged,
// put into the address or sent anywhere, and it is gone with the component.
//
// Every reveal has a generation from its request on: `hide` (also choosing another field, an edit, a delete) and leaving
// the component end the current one, so an answer in flight never shows, and neither does its failure. The options add
// what a caller needs beyond that:
// - `hideAfterMs`: a shown value is hidden again after this time;
// - `whileVisible`: hiding the page ends the reveal, and an answer that arrives while the page is hidden shows nothing.
// The caller's `load` does everything before the value may show - for the KAS login the hub's audit route of the reveal
// (`revealOrgKas`), which answers before the value is returned.
import { useCallback, useEffect, useRef, useState } from 'react';
import { requestErrorCode } from '../../core/requests/client';

export interface RevealOptions {
  /** Hide a shown value after this many milliseconds (default: it stays until `hide`). */
  readonly hideAfterMs?: number;
  /** End the reveal when the page is hidden, and show nothing that arrives while it is (default false). */
  readonly whileVisible?: boolean;
}

/** How a reveal ended: shown, failed with a code (`failure`), or stale (another reveal or `hide` came first). */
export type RevealOutcome = 'shown' | 'failed' | 'stale';

/** `T`: what a reveal shows - the value itself (the vault), or the value with what it belongs to (the KAS login's
 *  password with the ID and version of its record, so the caller shows it only beside that record). */
export interface Reveal<T = string> {
  /** The shown value, null while none is shown. */
  readonly value: T | null;
  /** A reveal is on its way. */
  readonly pending: boolean;
  /** The code of the failure of the current reveal, null without one. */
  readonly failure: string | null;
  /** Starts a reveal: `load` fetches the value; only the current reveal's answer shows (module comment). */
  readonly reveal: (load: () => Promise<T>) => Promise<RevealOutcome>;
  /** Hides the value, ends a pending reveal and clears its failure. */
  readonly hide: () => void;
}

const visible = (): boolean => document.visibilityState !== 'hidden';

export function useReveal<T = string>(options: RevealOptions = {}): Reveal<T> {
  const { hideAfterMs, whileVisible = false } = options;
  const generation = useRef(0);
  const [value, setValue] = useState<T | null>(null);
  const [pending, setPending] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const hide = useCallback(() => {
    generation.current += 1;
    setValue(null);
    setPending(false);
    setFailure(null);
  }, []);
  useEffect(() => {
    const changed = () => {
      if (whileVisible && !visible()) hide();
    };
    document.addEventListener('visibilitychange', changed);
    return () => {
      document.removeEventListener('visibilitychange', changed);
      // leaving the component ends a pending reveal: its answer finds no current generation
      generation.current += 1;
    };
  }, [hide, whileVisible]);
  useEffect(() => {
    if (value === null || hideAfterMs === undefined) return;
    const timer = setTimeout(hide, hideAfterMs);
    return () => clearTimeout(timer);
  }, [value, hideAfterMs, hide]);
  const reveal = useCallback(
    async (load: () => Promise<T>): Promise<RevealOutcome> => {
      const asked = (generation.current += 1);
      setValue(null);
      setFailure(null);
      setPending(true);
      try {
        const found = await load();
        if (generation.current !== asked) return 'stale';
        if (whileVisible && !visible()) {
          hide();
          return 'stale';
        }
        setPending(false);
        setValue(found);
        return 'shown';
      } catch (error) {
        if (generation.current !== asked) return 'stale';
        setPending(false);
        setFailure(requestErrorCode(error));
        return 'failed';
      }
    },
    [hide, whileVisible],
  );
  return { value, pending, failure, reveal, hide };
}
