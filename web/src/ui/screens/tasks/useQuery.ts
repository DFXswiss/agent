// The query of the task overview (ADR-906 section 6, work package WM-11): the text of the address's `#query=` turned into
// what the page asks of the hub and what it evaluates itself (`core/query/search.ts`). The names a query reads are the
// sealed profiles of the route's organization - its workgroups, topics, people, labels, the statuses, resolutions and
// own types of work management and its custom fields -, pulled once while a query is set; a key (`SEC-12`) is resolved
// to its task by the hub (`core/work/keys.ts`) before the query is resolved. Only while the hub has work management on.
import { useEffect, useMemo, useState } from 'react';
import { parsedQuery, isProblem, planned, queryNames, queryReader, writtenKeys } from '../../../core/query/search';
import type { QueryProblem } from '../../../core/query/search';
import type { Tree } from '../../../core/query/parse';
import type { Names } from '../../../core/query/plan';
import { loadFieldDefs, selectDefsByTopic } from '../../../core/tasks/fields';
import { loadLabels, selectLabels } from '../../../core/tasks/labels';
import type { OverviewQueryPart } from '../../../core/tasks/overview';
import { loadTopics, selectTopics } from '../../../core/tasks/tickets';
import { loadResolutionNames, loadWorkNames, selectMoveNames, selectWorkNames } from '../../../core/work/names';
import { resolveKey } from '../../../core/work/keys';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from './hooks';
import { usePeople } from './tickets';

/** What the page does with a query. */
export interface QueryState {
  /** The hub's parameter `query` for the list key (null: no hub part, or no query). */
  readonly hub: string | null;
  /** The browser's part over the loaded rows (null: none, or no query). */
  readonly part: OverviewQueryPart | null;
  /** Why the text is no query here (null: it is one, or there is none). */
  readonly problem: QueryProblem | null;
  /** The keys the query writes are being resolved. */
  readonly pending: boolean;
  /** The names of the organization a query is resolved with, also for the completion (null while `on` is false). */
  readonly names: Names | null;
}
const KEY = /^([A-Z][A-Z0-9]*)-([0-9]+)$/;

/** The query of `text` for `org` and the reader `userId`; nothing while `on` is false or the text is empty. */
export function useQuery(org: string, text: string, userId: string | null, on: boolean): QueryState {
  const { app } = useAppEnv();
  const active = on && text.trim() !== '' && userId !== null;
  // the sealed names the query field completes and a query is resolved with: read once while the field is shown
  useEffect(() => {
    if (!on) return;
    for (const load of [loadTopics, loadLabels, loadFieldDefs, loadWorkNames, loadResolutionNames]) {
      load(app.tasks, org).catch(() => 0);
    }
  }, [app, org, on]);
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  const people = usePeople(org);
  const topics = useStore(
    useMemo(() => selectTopics(org), [org]),
    app.store,
  );
  const labels = useStore(
    useMemo(() => selectLabels(org), [org]),
    app.store,
  );
  const work = useStore(
    useMemo(() => selectWorkNames(org), [org]),
    app.store,
  );
  const moves = useStore(
    useMemo(() => selectMoveNames(org), [org]),
    app.store,
  );
  // the custom fields of every topic (read by `queryNames` from the store; named here so a later read resolves again)
  const defs = useStore(
    useMemo(() => selectDefsByTopic(org), [org]),
    app.store,
  );
  const tree = useMemo((): Tree | QueryProblem | null => (active ? parsedQuery(text) : null), [active, text]);
  const keys = useMemo(() => (tree === null || isProblem(tree) ? [] : writtenKeys(tree)), [tree]);
  const keysText = keys.join(',');
  // the tasks the written keys name, resolved by the hub for this reader (a key that names none stays unresolved:
  // the resolver then refuses it as a name it does not know)
  const [resolved, setResolved] = useState<{ readonly keys: string; readonly tasks: ReadonlyMap<string, string> }>({
    keys: '',
    tasks: new Map(),
  });
  useEffect(() => {
    if (keysText === '') return;
    let stopped = false;
    void Promise.all(
      keysText.split(',').map(async (key): Promise<[string, string] | null> => {
        // a key of the parser's form (`writtenKeys`): upper-case letters and digits, a hyphen, digits
        const match = KEY.exec(key)!;
        const found = await resolveKey(app.tasks, org, work, match[1]!, Number(match[2]));
        return found.status === 'found' ? [found.task, key] : null;
      }),
    ).then((pairs) => {
      if (!stopped) setResolved({ keys: keysText, tasks: new Map(pairs.filter((pair) => pair !== null)) });
    });
    return () => {
      stopped = true;
    };
  }, [app, org, work, keysText]);
  // the reader's now for the part the browser evaluates (the hub answers each request at its own instant): the page's
  // clock, which moves on every 30 seconds as the list's times do
  const now = useNow(active, 30_000);
  const names = useMemo(
    () =>
      on
        ? queryNames(app.store.getState(), org, {
            workgroups: directory.workgroups,
            topics: new Map(topics.map((topic) => [topic.id, topic.name])),
            people: new Map(people.map((person) => [person.id, person.name])),
            labels: new Map(labels.map((label) => [label.id, label.name])),
            statuses: work.statuses,
            resolutions: moves.resolutions,
            types: work.types,
            tasks: keysText === '' ? new Map() : resolved.tasks,
          })
        : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `defs` is read from the store by `queryNames`
    [app, org, on, keysText, resolved, directory, topics, people, labels, work, moves, defs],
  );
  return useMemo((): QueryState => {
    const none: QueryState = { hub: null, part: null, problem: null, pending: false, names };
    if (!active || tree === null || names === null) return none;
    if (isProblem(tree)) return { ...none, problem: tree };
    if (keysText !== '' && resolved.keys !== keysText) return { ...none, pending: true };
    const found = planned(tree, names);
    if (isProblem(found)) return { ...none, problem: found };
    const reader = queryReader(userId!, now);
    const part =
      found.client === null && found.order.length === 0 ? null : { where: found.client, order: found.order, reader };
    return { hub: found.hub, part, problem: null, pending: false, names };
  }, [active, tree, names, keysText, resolved, userId, now]);
}
