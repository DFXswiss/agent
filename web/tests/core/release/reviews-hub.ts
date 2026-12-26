// The hub's answer of the two reviews of a release (`GET /v1/orgs/{org}/release-reviews`) for the core and UI tests.
import type { ReleaseReview, ReleaseReviews } from '../../../src/core/release/reviews';
import { AT, HEAD, NUMBER, OLD, REPO } from '../records/fixtures';

export const BASE = 'c'.repeat(40);

/** One review, not started and offered, with `changes`. */
export const review = (type: ReleaseReview['type'], changes: Partial<ReleaseReview> = {}): ReleaseReview => ({
  type,
  state: 'not_started',
  can_start: true,
  findings: null,
  at: null,
  head_sha: null,
  task: null,
  record_id: null,
  from_sha: null,
  builds_on: null,
  ...changes,
});

/** The answer for the pull request of the record fixtures at `HEAD`; `release` and `security` change its reviews. */
export const answer = (
  wg: string,
  changes: Partial<ReleaseReviews> = {},
  release: Partial<ReleaseReview> = {},
  security: Partial<ReleaseReview> = {},
): ReleaseReviews => ({
  repo: REPO.toLowerCase(),
  number: NUMBER,
  open: true,
  head_sha: HEAD,
  base_sha: BASE,
  start_in: [wg],
  reviews: [review('release_review', release), review('security_review', security)],
  ...changes,
});

/** The fields of an outdated result at the head `OLD`. */
export const OUTDATED = { state: 'outdated', head_sha: OLD, at: AT } as const;
