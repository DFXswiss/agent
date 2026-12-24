// The read shared by the configuration pages of work management (ADR-906 sections 1, 2 and 10; work package WM-19a):
// the hub's rows of a list (the issue types or the resolutions) and the sealed names of its kind, read again at every
// visit of a page, side by side (06-web.md section 12.2a, "The page reads everything it shows again at every visit"),
// and after every write (the rows as the hub holds them, never kept by the page). The names come from the store, which
// the read of the names and every write fill; a row's name is `configName` (named, locked, none). Whether the person
// may write is the verified log's: an admin of the organization (D-906-2; the hub decides again).
//
// Invariant 16: a reader whose verified log gives no right on the organization's scope opens no sealed name and the
// navigation hides the pages for that reader; such a reader who opens an address all the same reads nothing and is
// told that the organization's configuration is not open to them (`scope` `none`), never "loading", also after a read.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { requestErrorCode } from '../../../core/requests/client';
import { type ConfigName, configNames, readConfigNames } from '../../../core/work/config';
import { orgScope } from '../../../core/work/names';
import type { HubReadView } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import type { AppSession } from '../../../core/account/session';
import { useAppEnv } from '../../shell/context';
import { useOrgView } from '../tasks/hooks';

/** The read of a page: `loading` until this visit's read answered (again after "Reload" and a write). */
export type ConfigRead<T> =
  | { readonly status: 'loading'; readonly value: T | null }
  | { readonly status: 'ready'; readonly value: T }
  | { readonly status: 'error'; readonly code: string; readonly value: T | null };

export interface ConfigPage<T> {
  readonly read: ConfigRead<T>;
  /** Whether the person's verified log gives the organization's scope (`orgScope`). */
  readonly scope: 'unknown' | 'readable' | 'none';
  /** Whether the person is an admin of the organization (only an admin writes). */
  readonly admin: boolean;
  /** Reads the rows and the names again (after a failure, and after a write). */
  readonly reload: () => void;
}

/**
 * The rows of `org` (`load`) and the names of `kind`, read at this visit (module comment). The rows of an earlier read
 * stay while a new read runs and after it failed (`value`), so a write's re-read never empties the list.
 */
export function useConfigPage<T>(org: string, kind: string, load: (app: AppSession) => Promise<T>): ConfigPage<T> {
  const { app } = useAppEnv();
  const scope = useStore(orgScope(org), app.store);
  const { state, userId } = useOrgView(org);
  const admin = state !== null && userId !== null && state.isAdmin(userId);
  const [answer, setAnswer] = useState<{
    readonly org: string;
    readonly round: number;
    readonly value: T | null;
    readonly code: string | null;
  } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (scope !== 'readable') return;
    let live = true;
    Promise.all([load(app), readConfigNames(app.tasks, org, kind)]).then(
      ([value]) => live && setAnswer({ org, round, value, code: null }),
      (failure: unknown) =>
        live &&
        setAnswer((before) => ({
          org,
          round,
          value: before?.org === org ? before.value : null,
          code: requestErrorCode(failure),
        })),
    );
    return () => {
      live = false;
    };
    // `load` is a module-level function of the page; the round reads again
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [app, org, kind, scope, round]);
  const reload = useCallback(() => setRound((value) => value + 1), []);
  // a reader who lost the scope after the read keeps none of it (invariant 16): no row stays shown or paged
  const mine = answer?.org === org && scope !== 'none' ? answer : null;
  let read: ConfigRead<T>;
  if (mine === null || mine.round !== round) read = { status: 'loading', value: mine?.value ?? null };
  else if (mine.code !== null) read = { status: 'error', code: mine.code, value: mine.value };
  else read = { status: 'ready', value: mine.value as T };
  return { read, scope, admin, reload };
}

/** The read as the calm read state takes it (`ReadState`, `StaleFailure`). */
export function readView<T>(page: ConfigPage<T>): HubReadView {
  return {
    answer: page.read.status === 'loading' ? null : page.read.value,
    error: page.read.status === 'error' ? page.read.code : null,
    reload: page.reload,
  };
}

/** The names of `refs` of `kind` in `org`: the organization's events are selected (the same object while they are
 *  unchanged) and the names computed from them for the whole list at once. */
export function useConfigNames(org: string, kind: string, refs: readonly string[]): ReadonlyMap<string, ConfigName> {
  const { app } = useAppEnv();
  const scope = useStore((state) => state.events[org], app.store);
  const key = refs.join(' ');
  return useMemo(() => configNames(scope, kind, key === '' ? [] : key.split(' ')), [kind, key, scope]);
}
