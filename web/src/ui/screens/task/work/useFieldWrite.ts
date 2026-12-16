// One write of a field of the detail column (ADR-906 section 10; work package WM-08): the type, the parent, an epic's
// colour. The write is pending until the hub answers - the field keeps showing what the hub holds, a pending mark names
// what it waits for - and then shows the hub's answer: the store holds the new row when the hub accepted, the field keeps
// its value with the refusal in words when it refused. Each event is said once by the field's live region, and the
// control the write came from keeps the focus (`focusBack`).
import { useState } from 'react';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { type WorkFields, putFields } from '../../../../core/tasks/tickets';
import { pageRefusal, type Refused } from '../../../../core/work/transitions';
import { useAppEnv } from '../../../shell/context';
import { focusBack, useSaid } from './parts';

/** What a write says (module comment). */
export interface WriteWords {
  readonly pending: string;
  readonly accepted: string;
  readonly refused: (refused: Refused) => string;
}

export function useFieldWrite(row: TaskRow) {
  const { app } = useAppEnv();
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState<{ readonly refused: Refused; readonly text: string } | null>(null);
  const [said, say] = useSaid();
  /** Writes `fields`; `control` is the control the write came from, which keeps the focus. */
  const write = async (fields: WorkFields, words: WriteWords, control: () => HTMLElement | null) => {
    if (pending) return;
    setRefused(null);
    setPending(true);
    say(words.pending);
    try {
      await putFields(app.tasks, row, fields);
      say(words.accepted);
    } catch (failure) {
      const found = pageRefusal(failure);
      const text = words.refused(found);
      setRefused({ refused: found, text });
      say(text);
    } finally {
      setPending(false);
      focusBack(control());
    }
  };
  return { pending, refused, said, write, dismiss: () => setRefused(null) };
}
