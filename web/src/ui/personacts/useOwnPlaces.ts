// The workgroups a release is approved in, where the person may write (`release_wg`, ADR-3726), for the list page of the
// release action (`AllReleases`): the answer `PersonActs.tsx` reads on the page of the pull request, without the section.
// It reads every organization of the person on mount, on every live frame `pulls` of them and on every reconnect, every
// `EVERY_MS` while the page is visible only as a safety net, and asks GitHub for nothing: a repository the hub does not
// keep has no release.
import { useCallback, useEffect, useRef, useState } from 'react';
import { loadActs } from '../../core/personacts/acts';
import type { PullRef } from '../../core/pulls/address';
import { OVERVIEW_LIMIT } from '../calm/Overview';
import { useFreshReload } from '../hooks/useFreshReload';
import { usePullChanges } from '../hooks/usePullChanges';
import { useAppEnv } from '../shell/context';
import { EVERY_MS, type OwnPlace } from './PersonActs';

/** What the organizations `orgs` (their IDs in one text, null while they are not known) name: `places` is null until
 *  every one answered or failed; `failed` names those whose newest read failed, which keep the workgroup of their last
 *  answer. */
export function useOwnPlaces(
  pull: PullRef,
  orgs: string | null,
): { readonly places: readonly OwnPlace[] | null; readonly failed: readonly string[] } {
  const { app } = useAppEnv();
  const changes = usePullChanges(orgs);
  const [found, setFound] = useState<{
    readonly places: readonly OwnPlace[] | null;
    readonly failed: readonly string[];
  }>({ places: null, failed: [] });
  const known = useRef<ReadonlyMap<string, string>>(new Map());
  // the reads asked, and the one shown (as in `ReleaseReviews.tsx`)
  const asked = useRef(0);
  const shown = useRef(0);
  const reload = useCallback(async () => {
    if (orgs === null) return;
    asked.current += 1;
    const mine = asked.current;
    const ids = orgs.split(' ').filter((org) => org !== '');
    const named = new Map(known.current);
    const failed: string[] = [];
    await Promise.all(
      ids.map(async (org) => {
        try {
          const answer = await loadActs(app.tasks, org, pull, OVERVIEW_LIMIT);
          const wg = answer?.release_wg ?? null;
          if (wg === null) named.delete(org);
          else named.set(org, wg);
        } catch {
          failed.push(org);
        }
      }),
    );
    // an older answer that arrives late never replaces a newer one
    if (mine <= shown.current) return;
    shown.current = mine;
    known.current = named;
    // in the order of the organizations, whichever answered first
    const places = ids.flatMap((org): OwnPlace[] => {
      const wg = named.get(org);
      return wg === undefined ? [] : [{ org, wg }];
    });
    setFound({ places, failed });
  }, [app, pull, orgs]);
  // no answer for another pull request or other organizations counts any more
  useEffect(
    () => () => {
      shown.current = asked.current;
    },
    [reload],
  );
  useEffect(() => void reload(), [reload, changes]);
  useFreshReload(app.store, () => void reload(), EVERY_MS);
  return found;
}
