// The topics of an organization for the navigation of work management (ADR-906 section 10; work package WM-18): the
// sidebar, the list of topics and the topic shell. A topic is a sealed `topic.profile` of the organization's scope
// (ADR-107 section 7); its name is the newest verified profile, its key prefix the newest `topic.key` (WM-03), both
// opened by the reader's client - the hub holds neither (ADR-046). A page whose content they are - the list of topics,
// its full list and the shell of a topic - reads the topics and their key prefixes again at every visit, side by side
// (`fresh`: `readTopics`, `readTopicKeys`; 06-web.md section 12.2a, "The page reads everything it shows again at every
// visit"), and is `ready` once that read is back; the sidebar, which stays while pages change, pulls them once per
// sign-in (`loadTopics`, shared by every caller). They are ordered by name in code-point order as the agent tool orders
// them (`selectTopics`). A visit to another topic is a visit of its own (`visit`): the shell reads again.
//
// Invariant 16 (06-web.md section 12.1a): a reader whose verified log gives no right on the organization's scope - a
// support person - cannot open the organization's sealed events, reads nothing and has no topic: the list is `ready`
// and empty at once, never "loading" (`orgScope` tells that apart from a log that is not verified yet, which is
// loading).
import { useEffect, useMemo, useState } from 'react';
import { sendErrorCode } from '../../../core/tasks/send';
import { loadTopics, readTopics, selectTopics, type Topic } from '../../../core/tasks/tickets';
import { orgScope, readTopicKeys } from '../../../core/work/names';
import type { HubReadView } from '../../calm/ReadState';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';

/** The topics of an organization and the state of their pull: `loading` until the pull of this visit answered (also
 *  again after "Reload"). */
export type TopicList =
  | { readonly status: 'loading'; readonly topics: readonly Topic[] }
  | { readonly status: 'ready'; readonly topics: readonly Topic[] }
  | { readonly status: 'error'; readonly code: string; readonly topics: readonly Topic[] };

const NO_TOPICS: readonly Topic[] = [];

/** The topics of `org` (module comment): read again at this visit with `fresh` (`visit` names it), else once per
 *  sign-in; `retry` reads them again after a failure. */
export function useTopicList(org: string, fresh = false, visit = ''): TopicList & { readonly retry: () => void } {
  const { app } = useAppEnv();
  const scope = useStore(orgScope(org), app.store);
  const key = `${org} ${visit}`;
  const [pulled, setPulled] = useState<{ readonly key: string; readonly code: string | null } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (scope !== 'readable') return;
    let live = true;
    const read = fresh
      ? Promise.all([readTopics(app.tasks, org), readTopicKeys(app.tasks, org)])
      : loadTopics(app.tasks, org);
    read.then(
      () => live && setPulled({ key, code: null }),
      (failure: unknown) => live && setPulled({ key, code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, scope, round, fresh, key]);
  const select = useMemo(() => selectTopics(org), [org]);
  const topics = useStore(select, app.store);
  const mine = pulled?.key === key ? pulled : null;
  // "Reload" of a failure (`ReadState`): the visit's read starts anew, so the page is loading again until it is back
  const retry = () => {
    setPulled(null);
    setRound((value) => value + 1);
  };
  if (scope === 'none') return { status: 'ready', topics: NO_TOPICS, retry };
  if (mine === null) return { status: 'loading', topics, retry };
  if (mine.code !== null) return { status: 'error', code: mine.code, topics, retry };
  return { status: 'ready', topics, retry };
}

/** The read of `list` as the calm read state takes it (`ReadState`, `StaleFailure` of `ui/calm/ReadState.tsx`): no
 *  answer while it is loading, the failure's code, and "Reload". */
export function readView(list: TopicList & { readonly retry: () => void }): HubReadView {
  return {
    answer: list.status === 'loading' ? null : list.topics,
    error: list.status === 'error' ? list.code : null,
    reload: list.retry,
  };
}

/** The key prefix of each topic of `org` the reader opened (empty while none is read or for a reader without them). */
export function usePrefixes(org: string): ReadonlyMap<string, string> {
  const names = useWorkNames(org);
  return useMemo(() => new Map([...(names?.keys ?? new Map())].map(([topic, key]) => [topic, key.key])), [names]);
}
