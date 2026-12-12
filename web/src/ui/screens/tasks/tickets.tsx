// Shared parts of the captured tasks (E-41, ADR-107 section 7): the topics of the org (pulled once), the people a task
// may name (members and agent accounts of the verified log, named by the directory), the suggestions for GitHub
// organisation and repository (the logins of the user's GitHub identities, the workgroups' repository lists; free input
// stays allowed), and the badges of status and urgency shown by rows and the task page.
import { useEffect, useMemo } from 'react';
import { meOrgs } from '../../../core/account/session';
import { KIND as SETTINGS_KIND, selectCurrent, settingsOf } from '../../../core/wg-settings/settings';
import type { TaskRow } from '../../../core/store/slices/tasks';
import type { StoreState } from '../../../core/store/store';
import { pullOnce } from '../../../core/tasks/pull';
import {
  assignablePeople,
  loadTopics,
  selectTopics,
  taskStatus,
  taskUrgency,
  type Topic,
} from '../../../core/tasks/tickets';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useIdentities } from '../../settings/sections/github/identities';
import { useAppEnv } from '../../shell/context';
import type { OrgState } from '../../../core/log/state';
import { orgEntry } from '../../../core/store/slices/orgs';
import { useDirectories, useDirectory, useOrgView } from './hooks';
import '../../../core/i18n/lazy/tickets';

/** The topics of `org` by name; pulls them once. */
export function useTopics(org: string): readonly Topic[] {
  const { app } = useAppEnv();
  useEffect(() => {
    loadTopics(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const select = useMemo(() => selectTopics(org), [org]);
  return useStore(select, app.store);
}

/**
 * A selector of the topics of the organizations in `key` (IDs joined by commas, at least one), by organization: the
 * same map while every organization's list is the same array. Create it once per key.
 */
export function selectTopicsOf(key: string): (state: StoreState) => ReadonlyMap<string, readonly Topic[]> {
  let last: ReadonlyMap<string, readonly Topic[]> | null = null;
  return (state) => {
    const next = new Map(key.split(',').map((org) => [org, selectTopics(org)(state)]));
    if (last === null || [...next].some(([org, found]) => last!.get(org) !== found)) last = next;
    return last;
  };
}

/** The topics of several organizations (the task dashboard, ADR-108); pulls them once. */
export function useTopicsOf(orgs: readonly string[]): ReadonlyMap<string, readonly Topic[]> {
  const { app } = useAppEnv();
  const key = orgs.join(',');
  useEffect(() => {
    for (const org of key.split(',')) loadTopics(app.tasks, org).catch(() => 0);
  }, [app, key]);
  const select = useMemo(() => selectTopicsOf(key), [key]);
  return useStore(select, app.store);
}

/** A person a task may name: ID and shown name. */
export interface Person {
  readonly id: string;
  readonly name: string;
}

/** The members and agent accounts of `org` (empty until the log is verified). */
export function usePeople(org: string): readonly Person[] {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return useMemo(
    () => (state === null ? [] : assignablePeople(state).map((id) => ({ id, name: personName(t, directory, id) }))),
    [state, directory, t],
  );
}

/** The people of several organizations (each once, named by the first organization that has them). */
export function usePeopleOf(orgs: readonly string[]): readonly Person[] {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const directories = useDirectories(orgs);
  const key = orgs.join(',');
  const select = useMemo(() => selectLogs(key), [key]);
  const logs = useStore(select, app.store);
  return useMemo(() => {
    const found = new Map<string, Person>();
    for (const [org, state] of logs) {
      for (const id of assignablePeople(state)) {
        if (!found.has(id)) found.set(id, { id, name: personName(t, directories.get(org)!, id) });
      }
    }
    return [...found.values()];
  }, [logs, directories, t]);
}

/**
 * A selector of the verified states of the organizations in `key` (IDs joined by commas, at least one) that have one
 * (the same map while unchanged).
 */
export function selectLogs(key: string): (state: StoreState) => ReadonlyMap<string, OrgState> {
  let last: ReadonlyMap<string, OrgState> | null = null;
  return (state) => {
    const next = new Map(
      key.split(',').flatMap((org): [string, OrgState][] => {
        const log = orgEntry(state.orgs, org).log;
        return log === null ? [] : [[org, log.state]];
      }),
    );
    const same =
      last !== null && last.size === next.size && [...next].every(([org, found]) => last!.get(org) === found);
    if (!same) last = next;
    return last!;
  };
}

/**
 * Every organization of the user for the pages of all tasks (ADR-108): the route's organization `org` first, then the
 * others of `GET /v1/me` (`all`, the same array while they are the same), with the verified state of each that has
 * one (`logs`; the others appear once verified).
 */
export function useUserOrgs(org: string): {
  readonly all: readonly string[];
  readonly logs: ReadonlyMap<string, OrgState>;
} {
  const { app } = useAppEnv();
  const profile = useStore((store) => store.me.profile, app.store);
  const allKey = [org, ...meOrgs(profile).flatMap((item) => (item.org_id === org ? [] : [item.org_id]))].join(',');
  const all = useMemo(() => allKey.split(','), [allKey]);
  const selectAll = useMemo(() => selectLogs(allKey), [allKey]);
  const logs = useStore(selectAll, app.store);
  return { all, logs };
}

/** Suggestions for the GitHub organisation and repository of a task of the workgroups `wgs`. */
export interface GithubSuggestions {
  readonly orgs: readonly string[];
  readonly repos: readonly string[];
}

const unique = (values: readonly string[]): string[] =>
  [...new Map(values.map((value) => [value.toLowerCase(), value])).values()].sort((a, b) => a.localeCompare(b));

/**
 * A selector of the repository lists of the workgroups of `key` (IDs joined by commas), merged and sorted; it returns
 * the same array while the lists are equal (a stable snapshot for `useStore`). Create it once per key.
 */
export function selectRepositories(key: string): (store: StoreState) => readonly string[] {
  let last: string[] = [];
  return (store) => {
    const next = unique(
      (key === '' ? [] : key.split(',')).flatMap((wg) => settingsOf(selectCurrent(wg)(store)).repositories),
    );
    if (next.join() !== last.join()) last = next;
    return last;
  };
}

/** The suggestions (module comment); pulls the workgroups' settings once. */
export function useGithubSuggestions(org: string, wgs: readonly string[]): GithubSuggestions {
  const { app } = useAppEnv();
  const { state: identities } = useIdentities();
  const key = wgs.join(',');
  useEffect(() => {
    for (const wg of key === '' ? [] : key.split(',')) {
      pullOnce(app.tasks, org, wg, { kinds: [SETTINGS_KIND] }).catch(() => 0);
    }
  }, [app, org, key]);
  const select = useMemo(() => selectRepositories(key), [key]);
  const repos = useStore(select, app.store);
  return useMemo(() => {
    const logins = identities.identities.flatMap((item) => (item.status === 'verified' ? [item.account.login] : []));
    return { orgs: unique([...logins, ...repos.map((repo) => repo.split('/')[0]!)]), repos };
  }, [identities, repos]);
}

const STATUS_BADGE: Readonly<Record<string, string>> = {
  todo: 'bg-gray-100 text-gray-900',
  inProgress: 'bg-blue-100 text-blue-900',
  completed: 'bg-green-100 text-green-900',
};

const URGENCY_BADGE: Readonly<Record<string, string>> = {
  low: 'bg-gray-100 text-gray-800',
  normal: 'bg-gray-100 text-gray-800',
  high: 'bg-amber-100 text-amber-900',
  urgent: 'bg-red-100 text-red-900',
};

/** The status of a task as a badge. */
export function StatusBadge({ row, testId }: { readonly row: TaskRow; readonly testId: string }) {
  const { t } = useI18n();
  const status = taskStatus(row);
  return (
    <span
      className={`self-start rounded px-2 text-xs ${STATUS_BADGE[status]}`}
      data-testid={testId}
      data-status={status}
    >
      {t('tickets.row.status', { status: t(`tickets.status.${status}`) })}
    </span>
  );
}

/** The urgency of a task as a badge. */
export function UrgencyBadge({ row, testId }: { readonly row: TaskRow; readonly testId: string }) {
  const { t } = useI18n();
  const urgency = taskUrgency(row);
  return (
    <span
      className={`self-start rounded px-2 text-xs ${URGENCY_BADGE[urgency]}`}
      data-testid={testId}
      data-urgency={urgency}
    >
      {t('tickets.row.urgency', { urgency: t(`tickets.urgency.${urgency}`) })}
    </span>
  );
}

/** The name of a topic ID (the generic word while its `topic.profile` is not read). */
export function topicLabel(t: (key: string) => string, topics: readonly Topic[], id: string): string {
  return topics.find((topic) => topic.id === id)?.name ?? t('tickets.topic.unknown');
}
