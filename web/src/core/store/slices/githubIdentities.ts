// Slice `githubIdentities` (ADR-078, 06-web.md section 8.1): the user's GitHub identities as
// `core/github/identities.ts` last loaded them – own records verified and opened (login, name, source, scopes,
// whether a signing key exists; never a token or a key seed), company records by metadata only (no browser can open
// them, KM-35; a GitHub App with its ID and slug, ADR-681) – with the defaults of the organizations and workgroups
// (`unknown` until loaded), the workgroups each company record is enabled for (ADR-113; null from a hub that does
// not send them), the release a change of the primary account left off (`notMoved`, ADR-636) and per workgroup the
// records a task may choose and the one "Automatic" acts with as the hub computed them (`choices`, E-58). Read by the
// GitHub settings, the company accounts screen, the workgroup settings, the task's identity choice and the Operations
// tab.
import type { GithubChoice, GithubDefault, GithubEnablement, GithubIdentity } from '../../github/identities';
import type { Slice, Store } from '../store';

/** A release of the own connection that did not follow the primary mark: the workgroups to release it to again, and
 *  whether the mark moved (`core/github/release.ts` `ReleaseNotMoved`). */
export interface GithubNotMoved {
  readonly wgs: readonly string[];
  readonly promoted: boolean;
}

export interface GithubIdentitiesState {
  readonly status: 'unknown' | 'loaded';
  readonly identities: readonly GithubIdentity[];
  readonly defaults: readonly GithubDefault[];
  readonly enablement: readonly GithubEnablement[] | null;
  readonly choices: readonly GithubChoice[];
  /** Counts the changes of an account made here (`forgetGithubIdentities`): a view that shows a choice reads again. */
  readonly changes: number;
  /** Kept until the next change of an account or a saved release: the settings and their list page name it. */
  readonly notMoved: GithubNotMoved | null;
}

declare module '../store' {
  interface StoreState {
    githubIdentities: GithubIdentitiesState;
  }
}

export const slice: Slice<'githubIdentities'> = {
  name: 'githubIdentities',
  initial: () => ({
    status: 'unknown',
    identities: [],
    defaults: [],
    enablement: null,
    choices: [],
    changes: 0,
    notMoved: null,
  }),
};

export function setGithubIdentities(
  store: Store,
  identities: readonly GithubIdentity[],
  defaults: readonly GithubDefault[],
  enablement: readonly GithubEnablement[] | null,
  choices: readonly GithubChoice[],
): void {
  store.update('githubIdentities', (state) => ({
    ...state,
    status: 'loaded',
    identities,
    defaults,
    enablement,
    choices,
  }));
}

/** An account changed: what was loaded for the choices no longer holds, and the next view that needs it loads it. */
export function forgetGithubIdentities(store: Store): void {
  store.update('githubIdentities', (state) => ({
    ...slice.initial(),
    changes: state.changes + 1,
    notMoved: state.notMoved,
  }));
}

export function setGithubNotMoved(store: Store, notMoved: GithubNotMoved | null): void {
  store.update('githubIdentities', (state) => ({ ...state, notMoved }));
}
