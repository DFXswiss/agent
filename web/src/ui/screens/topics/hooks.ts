// The topics of an organization for the navigation of work management (ADR-906 section 10; work package WM-18): the
// sidebar, the list of topics and the topic shell. A topic is a sealed `topic.profile` of the organization's scope
// (ADR-107 section 7); its name is the newest verified profile, its key prefix the newest `topic.key` (WM-03), both
// opened by the reader's client - the hub holds neither (ADR-046). A page whose content they are - the list of topics,
// its full list and the shell of a topic - reads the topics and their key prefixes again at every visit, side by side
// (`fresh`: `readTopics`, `readTopicKeys`; 06-web.md section 12.2a, "The page reads everything it shows again at every
// visit"), and is `ready` once that read is back; the sidebar, which stays while pages change, pulls them once per
// sign-in (`loadTopics`, shared by every caller). They are ordered by name in code-point order as the agent tool orders
// them (`selectTopics`). A reader who cannot open the organization's sealed events - a support person (invariant 16) -
// reads nothing and has no topic.
import { useEffect, useMemo, useState } from 'react';
import { sendErrorCode } from '../../../core/tasks/send';
import { loadTopics, readTopics, selectTopics, type Topic } from '../../../core/tasks/tickets';
import { orgSealed, readTopicKeys } from '../../../core/work/names';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useWorkNames } from '../../work/hooks';

/** The topics of an organization and the state of their pull: `loading` until the first pull answered. */
export type TopicList =
  | { readonly status: 'loading'; readonly topics: readonly Topic[] }
  | { readonly status: 'ready'; readonly topics: readonly Topic[] }
  | { readonly status: 'error'; readonly code: string; readonly topics: readonly Topic[] };

/** The topics of `org` (module comment): read again at this visit with `fresh`, else once per sign-in; `retry` reads
 *  them again after a failure. */
export function useTopicList(org: string, fresh = false): TopicList & { readonly retry: () => void } {
  const { app } = useAppEnv();
  const readable = useStore(orgSealed(org), app.store);
  const [pulled, setPulled] = useState<{ readonly org: string; readonly code: string | null } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!readable) return;
    let live = true;
    const read = fresh
      ? Promise.all([readTopics(app.tasks, org), readTopicKeys(app.tasks, org)])
      : loadTopics(app.tasks, org);
    read.then(
      () => live && setPulled({ org, code: null }),
      (failure: unknown) => live && setPulled({ org, code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, readable, round, fresh]);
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
