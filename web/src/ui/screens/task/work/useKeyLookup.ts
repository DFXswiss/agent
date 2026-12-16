// A key typed into a picker of the task page (ADR-906 section 2, "Keys everywhere": both clients accept a key wherever a
// task is named; work package WM-08): the link form and the parent picker. The key is resolved through the hub
// (`resolveKey` of `core/work/keys.ts`: the topic that holds its prefix now, then one that held it before; two topics
// that hold it alike are ambiguous, never a guess), and the task's row is read through the hub (`GET /v1/tasks/{task}`).
// A key that names no task and a key of a task the reader cannot read answer with the same words (invariant 2): the
// hub answers both `404`. A key the task no longer holds (a former key) resolves for good and is said to be one.
//
// While work management is off and for a reader without the organization key (invariant 16: a key stays plain text)
// nothing is resolved: the text is searched as before. The lookup waits until the typing rests and drops an answer to
// an earlier text.
import { useEffect, useState } from 'react';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { HubError } from '../../../../core/net/signedFetch';
import { loadTask } from '../../../../core/tasks/send';
import { type KeyMiss, resolveKey } from '../../../../core/work/keys';
import { typedKey } from '../../../../core/work/parents';
import { useAppEnv } from '../../../shell/context';
import { useWorkNames } from '../../../work/hooks';

/** How long the typing rests before a key is resolved. */
export const KEY_REST_MS = 250;

export type KeyLookup =
  | { readonly status: 'none' }
  | { readonly status: 'resolving'; readonly key: string }
  | { readonly status: 'found'; readonly key: string; readonly row: TaskRow; readonly former: boolean }
  | { readonly status: 'missed'; readonly key: string; readonly reason: KeyMiss };

const NONE: KeyLookup = { status: 'none' };

/** The task the key in `text` names (module comment); `none` for a text that is no key or where keys are off. */
export function useKeyLookup(org: string, text: string): KeyLookup {
  const { app } = useAppEnv();
  const names = useWorkNames(org);
  const typed = names === null ? null : typedKey(text);
  const key = typed === null ? null : `${typed.prefix}-${typed.number}`;
  const [found, setFound] = useState<KeyLookup>(NONE);
  useEffect(() => {
    if (names === null || key === null) return;
    const [prefix, digits] = key.split('-') as [string, string];
    let live = true;
    const done = (next: KeyLookup) => {
      if (live) setFound(next);
    };
    const timer = setTimeout(() => {
      // a prefix of no topic the reader opened resolves through no topic: the words of an unknown key, no request
      void resolveKey(app.tasks, org, names, prefix, Number(digits)).then(async (resolved) => {
        if (resolved.status === 'missed') return done({ status: 'missed', key, reason: resolved.reason });
        // the hub's `404` (no task, or one the reader cannot read) is the words of an unknown key; any other failure
        // is said as one ("could not be opened"), never as an answer about the task - as `resolveKey` does
        const read = await loadTask(app.tasks, resolved.task).then(
          (row): TaskRow | KeyMiss => row,
          (failure: unknown): KeyMiss =>
            failure instanceof HubError && failure.code === 'not_found' ? 'not_found' : 'unavailable',
        );
        done(
          typeof read === 'string'
            ? { status: 'missed', key, reason: read }
            : { status: 'found', key, row: read, former: resolved.former === true },
        );
      });
    }, KEY_REST_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [app, org, names, key]);
  if (key === null) return NONE;
  return found.status !== 'none' && 'key' in found && found.key === key ? found : { status: 'resolving', key };
}
