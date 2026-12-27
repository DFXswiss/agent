// The address of a list page of one pull request in one workgroup (`/github/:owner/:repo/pull/:number/<list>/:org/:wg`),
// below the page of the pull request: the merge history, what a release brings and the steps of its rollout.
import { useMemo } from 'react';
import { useParams } from 'react-router-dom';
import type { PullRef } from '../../core/pulls/address';
import { deepLinkPath, deepLinkRef } from '../../core/pulls/deeplink';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

/** A pull request in one workgroup of an organization. */
export interface PullPlace {
  readonly pull: PullRef;
  readonly org: string;
  readonly wg: string;
}

/** The place the address names, null for a malformed one, and a key that is another one for another place. */
export function usePullPlace(): { readonly place: PullPlace | null; readonly key: string } {
  const { owner, repo, number, org, wg } = useParams();
  return useMemo(() => {
    const pull = deepLinkRef({ owner, repo, number });
    if (pull === null || org === undefined || !UUID.test(org) || wg === undefined || !UUID.test(wg)) {
      return { place: null, key: '' };
    }
    return { place: { pull, org, wg }, key: `${pull.repo} ${pull.number} ${org} ${wg}` };
  }, [owner, repo, number, org, wg]);
}

/** The place when it names a pull request of the one repository that is released this way (ADR-1821), else null. */
export const releasePlace = (place: PullPlace | null): PullPlace | null =>
  place !== null && place.pull.repo.toLowerCase() === RELEASE_REPOSITORY.toLowerCase() ? place : null;

/** The address of the list page `list` of a pull request in one workgroup. */
export const pullListPath = ({ pull, org, wg }: PullPlace, list: string): string =>
  `${deepLinkPath(pull)}/${list}/${encodeURIComponent(org)}/${encodeURIComponent(wg)}`;
