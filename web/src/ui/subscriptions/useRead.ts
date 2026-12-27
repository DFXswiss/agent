// A read a page repeats, held in its state (`core/subscriptions/read.ts`): `begin` numbers the next read, whose answers
// and failure count only as far as no later read has answered; what an earlier right read is not shown.
import { useCallback, useRef, useState } from 'react';
import {
  amended,
  answered,
  offered,
  quieted,
  type Read,
  readFor,
  refused,
  unread,
} from '../../core/subscriptions/read';

/** What one read says, in its generation. */
export interface ReadRun<T> {
  readonly generation: number;
  readonly offer: (next: (held: T | null) => T) => void;
  readonly answer: (next: (held: T | null) => T) => void;
  readonly refuse: (error: string | null) => void;
  readonly amend: (next: (held: T) => T) => void;
}

/** `right`: the right the reads are made with now. `at` goes on with a read already begun. */
export function useRead<T>(right: boolean) {
  const [known, setKnown] = useState<Read<T>>(() => unread(right));
  const issued = useRef(0);
  const at = useCallback(
    (generation: number): ReadRun<T> => {
      const id = { right, generation };
      return {
        generation,
        offer: (next) => setKnown((held) => offered(held, id, next)),
        answer: (next) => setKnown((held) => answered(held, id, next)),
        refuse: (error) => setKnown((held) => refused(held, id, error)),
        amend: (next) => setKnown((held) => amended(held, id, next)),
      };
    },
    [right],
  );
  const begin = useCallback(() => {
    issued.current += 1;
    return at(issued.current);
  }, [at]);
  const quiet = useCallback(() => setKnown(quieted), []);
  return { read: readFor(known, right), at, begin, quiet };
}
