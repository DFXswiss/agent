// What the pull-request pages of a workgroup share (KOR-48, ADR-084; calm pages WP-6): the landing page
// `/o/:org/w/:wg/pulls`, its full list `/o/:org/w/:wg/pulls/all`, every responsible person of its pull requests older
// than 24 hours `/o/:org/w/:wg/pulls/people` (PR-STALE-BY-PERSON) and its list of the merged pull requests whose
// reviews or fixes are pending `/o/:org/w/:wg/pulls/obligations` (ADR-1153); the default workgroup's former addresses
// below `/o/:org/pulls` lead to these (ADR-1516 section 6).
//
// - `usePullsScope`: the route's organization and workgroup (the default workgroup without `:wg`), whether the user may
//   read it (a workgroup the user cannot read is "not found": existence is not revealed, 03-api.md section 1), whether
//   the user may write in it (link, unlink, "Fix conflicts"), the workgroups the user reads (the default workgroup
//   first, the others by ID) with their decrypted names, and the addresses of the landing page and its sub-pages of a
//   workgroup (`path`).
// - `Levels`: the workgroups as the level bar (one link per workgroup to the same page of that workgroup), shown when
//   the user reads more than one.
// - `ScopeGate`: the loading and "not found" states of the pages.
// - `useLocked`: whether the workgroup is being unlocked for the user (no key of its current epoch yet).
import { type ReactNode, useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { WG } from '../../../core/log/state';
import { selectUnlock } from '../../../core/org/unlock';
import { levelCurrent } from '../../../core/pulls/view';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from '../tasks/hooks';
import '../../../core/i18n/lazy/pulls';

export interface PullsScope {
  readonly org: string;
  readonly wg: string;
  readonly writer: boolean;
  readonly workgroups: readonly string[];
  readonly wgName: (id: string) => string;
  /** The landing page of a workgroup, its full list with `all` (true or `'all'`), with `'people'` every responsible
   *  person of its pull requests older than 24 hours (PR-STALE-BY-PERSON), or with `'obligations'` its list of the
   *  merged pull requests whose reviews or fixes are pending (ADR-1153). */
  readonly path: (wg: string, page?: boolean | PullsPage) => string;
  /** The address of a sub-page, which stays when a page replaces `path` (the one page "Pull Requests"). */
  readonly list: (wg: string, page: PullsPage) => string;
}

/** A sub-page of the landing page: the full list, every responsible person of the old pull requests, or the merged pull
 *  requests with an open obligation. */
export type PullsPage = 'all' | 'people' | 'obligations';

export type ScopeState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'not-found' }
  | { readonly kind: 'ready'; readonly scope: PullsScope };

/** The scope of the route (module comment); `chosen` is the workgroup a page without `:wg` names in its address (the
 *  one page "Pull Requests", its query `wg`), '' or absent for the default workgroup. */
export function usePullsScope(chosen = ''): ScopeState {
  const { org, wg: param } = useParams() as { readonly org: string; readonly wg?: string };
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  if (state === null || userId === null) return { kind: 'loading' };
  const wg = param ?? (chosen === '' ? state.defaultWg : chosen);
  if (!state.canRead(userId, WG, wg)) return { kind: 'not-found' };
  // every member reads the default workgroup; it comes first, the others by ID
  const others = state
    .readableScopes(userId)
    .filter(([scope, id]) => scope === WG && id !== state.defaultWg)
    .map(([, id]) => id);
  const base = `/o/${encodeURIComponent(org)}`;
  return {
    kind: 'ready',
    scope: {
      org,
      wg,
      writer: state.canWriteWg(userId, wg),
      workgroups: [state.defaultWg, ...others.sort()],
      wgName: (id) => directory.workgroups.get(id) ?? t('pulls.wg.unnamed'),
      path: (id, page = false) => {
        const sub = page === true ? 'all' : page === false ? null : page;
        return `${base}/w/${encodeURIComponent(id)}/pulls${sub === null ? '' : `/${sub}`}`;
      },
      list: (id, page) => `${base}/w/${encodeURIComponent(id)}/pulls/${page}`,
    },
  };
}

/** Whether the user may read the workgroup but holds no key of its current epoch yet (ADR-058 section 2): its links
 *  cannot be opened or made then, so the pages show the "being unlocked" line instead of the list and offer no link. */
export function useLocked(org: string, wg: string): boolean {
  const { app } = useAppEnv();
  const select = useMemo(() => selectUnlock(org, wg), [org, wg]);
  return useStore(select, app.store) !== null;
}

/** The loading and "not found" states, else the page of the scope (`wg` as `chosen` of `usePullsScope`). */
export function ScopeGate({
  children,
  wg = '',
}: {
  readonly children: (scope: PullsScope) => ReactNode;
  readonly wg?: string;
}) {
  const { t } = useI18n();
  const found = usePullsScope(wg);
  if (found.kind === 'loading') {
    return (
      <p className="p-4" data-testid="pulls.screen.loading">
        {t('pulls.screen.loading')}
      </p>
    );
  }
  if (found.kind === 'not-found') {
    return (
      <p className="p-4" data-testid="pulls.not-found">
        {t('pulls.not-found')}
      </p>
    );
  }
  return children(found.scope);
}

/** The workgroups the user reads as the level bar of a page (`all`: the full lists, or the sub-page it names). */
export function Levels({ scope, all = false }: { readonly scope: PullsScope; readonly all?: boolean | PullsPage }) {
  const { t } = useI18n();
  if (scope.workgroups.length < 2) return null;
  return (
    // the design's tabs of the workgroups (the prototype's `pullTabs`): the current one in the text colour on a 2 px line
    <nav
      aria-label={t('pulls.levels')}
      className="flex min-w-0 gap-1 overflow-x-auto border-b border-gray-200 [scrollbar-width:none]"
      data-testid="pulls.levels"
    >
      {scope.workgroups.map((id) => (
        <Link
          key={id}
          to={scope.path(id, all)}
          aria-current={levelCurrent(id, scope.wg)}
          className="-mb-px flex min-h-11 shrink-0 items-center whitespace-nowrap border-b-2 border-transparent px-4 text-sm font-medium text-gray-600 hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 aria-[current=page]:border-blue-700 aria-[current=page]:text-gray-900"
          data-testid="pulls.level"
          data-wg={id}
        >
          {scope.wgName(id)}
        </Link>
      ))}
    </nav>
  );
}
