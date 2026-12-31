// The hub's figures of a workgroup's linked pull requests on the page "Pull Requests" (ADR-1516 section 15), kept as the
// hub holds them while the page is open, by the same means as the figures of the organization beside them
// (`useOrgRead`): read again on every live frame `pulls` of the organization, every `FALLBACK_MS` while the page is
// visible, when it becomes visible or its window gets the focus again, and after a reconnect of the live channel (the
// shared `useFreshReload`). One read at a time: what asks while one runs gets one follow-up after it, however many ask,
// and the figures shown stay until the answer.
//
// The live frame `pr_watch` asks for nothing: the hub works the figures out in a pass after it sends that frame
// (`agent_hub.contexts.linkstates`), so a read at once would answer the figures from before.
import { useCallback, useEffect, useRef } from 'react';
import type { LinkQuery } from '../../../core/pulls/queries';
import { useFreshReload } from '../../hooks/useFreshReload';
import { type QueryLinks, useLinkQuery } from '../../pulls/useLinkQuery';
import { useAppEnv } from '../../shell/context';
import { useChanges } from '../repos/hooks';
import { FALLBACK_MS } from './OpenPullsScreen';

/** The figures of `query` (module comment), null while the page cannot name it yet: nothing is read then. */
export function useLinkFigures(org: string, wg: string, query: LinkQuery | null): QueryLinks {
  const { app } = useAppEnv();
  const links = useLinkQuery(org, wg, query, false);
  const { list, refresh } = links;
  const followUp = useRef(false);
  const ask = useCallback(() => {
    followUp.current = !refresh();
  }, [refresh]);
  // the read that ran has ended: the one follow-up
  useEffect(() => {
    if (followUp.current && list.status !== 'loading') ask();
  }, [list, ask]);
  // a new frame only: the list reads by itself when it is shown
  const changes = useChanges(org);
  const seen = useRef(changes);
  useEffect(() => {
    if (seen.current === changes) return;
    seen.current = changes;
    ask();
  }, [changes, ask]);
  useFreshReload(app.store, ask, FALLBACK_MS, { focus: true });
  return links;
}
