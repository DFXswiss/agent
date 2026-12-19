// The topics of an organization for the navigation of work management (ADR-906 section 10; work package WM-18): the
// sidebar, the list of topics and the topic shell. A topic is a sealed `topic.profile` of the organization's scope
// (ADR-107 section 7); its name is the newest verified profile, its key prefix the newest `topic.key` (WM-03), both
// opened by the reader's client - the hub holds neither (ADR-046). The list is pulled once per sign-in (`loadTopics`,
// shared by every caller), ordered by name in code-point order as the agent tool orders it (`selectTopics`). A reader
// who cannot open the organization's sealed events - a support person (invariant 16) - pulls nothing and has no topic.
import { useEffect, useMemo, useState } from 'react';
import { sendErrorCode } from '../../../core/tasks/send';
import { loadTopics, selectTopics, type Topic } from '../../../core/tasks/tickets';
import { orgSealed } from '../../../core/work/names';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';

/** The topics of an organization and the state of their pull: `loading` until the first pull answered. */
export type TopicList =
  | { readonly status: 'loading'; readonly topics: readonly Topic[] }
  | { readonly status: 'ready'; readonly topics: readonly Topic[] }
  | { readonly status: 'error'; readonly code: string; readonly topics: readonly Topic[] };

/** The topics of `org` (module comment); `retry` pulls them again after a failure. */
export function useTopicList(org: string): TopicList & { readonly retry: () => void } {
  const { app } = useAppEnv();
  const readable = useStore(orgSealed(org), app.store);
  const [pulled, setPulled] = useState<{ readonly org: string; readonly code: string | null } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!readable) return;
    let live = true;
    loadTopics(app.tasks, org).then(
      () => live && setPulled({ org, code: null }),
      (failure: unknown) => live && setPulled({ org, code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, readable, round]);
  const select = useMemo(() => selectTopics(org), [org]);
  const topics = useStore(select, app.store);
  const retry = () => {
    setPulled(null);
    setRound((value) => value + 1);
  };
  const mine = pulled?.org === org ? pulled : null;
  if (mine === null) return { status: 'loading', topics, retry };
  if (mine.code !== null) return { status: 'error', code: mine.code, topics, retry };
  return { status: 'ready', topics, retry };
}

/** The key prefix of each topic of `org` the reader opened (empty while none is read or for a reader without them). */
export function usePrefixes(org: string): ReadonlyMap<string, string> {
  const names = useWorkNames(org);
  return useMemo(() => new Map([...(names?.keys ?? new Map())].map(([topic, key]) => [topic, key.key])), [names]);
}
