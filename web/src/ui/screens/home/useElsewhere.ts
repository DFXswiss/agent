// The read of the other organizations with tasks of a situation (`core/attention/organizations.ts`), for the one link with
// their number and for the page of all of them.
//
// - It reads when it is shown, on every live frame `attention_orgs` (`core/store/slices/attentionOrgs.ts`: the hub counted
//   a change) and after every reconnect, at most once a second and not while the tab is hidden (`throttled`). The frame is
//   the path of the news: no timer reads, so none hides a lost one. Only a failed read is asked again after
//   `AGAIN_MS`, and "Finished today" begins again at the next local midnight.
// - The page reads further pages while scrolling; a new read covers the pages read so far (`usePagedList`).
import { useCallback, useEffect, useId, useRef } from 'react';
import { localMidnight, throttled } from '../../../core/attention/load';
import { type OrgTasks, readOrganizations } from '../../../core/attention/organizations';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { type PagedList, usePagedList } from '../members/usePagedList';
import type { ElsewhereOf } from './Elsewhere';

/** When a failed read is asked again. */
export const AGAIN_MS = 30_000;
/** How often the day is looked at while "Finished today" is shown. */
const DAY_CHECK_MS = 60_000;

const orgKey = (row: OrgTasks): string => row.org;

/** The organizations other than `org` with tasks of `what`, as far as they are read, with the hub's number of them. */
export function useElsewhere(org: string, what: ElsewhereOf): PagedList<OrgTasks> {
  const { app } = useAppEnv();
  const of = 'by' in what ? 'open' : what.show;
  const today = of === 'done';
  const now = useNow(today, DAY_CHECK_MS);
  const since = today ? localMidnight(now) : null;
  const read = useCallback(
    (before: string | null) => readOrganizations(app.tasks.client, { of, without: org, since }, before),
    [app, of, org, since],
  );
  const list = usePagedList(read, orgKey, null);
  const { reload, code } = list;
  // no organization ID, which the counters of one organization are throttled by
  const key = `elsewhere ${useId()}`;
  const again = useCallback(
    () =>
      throttled(app.tasks, key, () => {
        reload();
        return Promise.resolve();
      }),
    [app, key, reload],
  );
  const pulses = useStore((state) => state.attentionOrgs.pulses, app.store);
  const seen = useRef(pulses);
  useEffect(() => {
    if (seen.current === pulses) return;
    seen.current = pulses;
    again();
  }, [pulses, again]);
  useLiveReload(app.store, again);
  useEffect(() => {
    if (code === null) return;
    const timer = setInterval(again, AGAIN_MS);
    return () => clearInterval(timer);
  }, [code, again]);
  return list;
}
