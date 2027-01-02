// The hub's answers of the two reviews of a release (`GET /v1/me/release-reviews`) for the core and UI tests.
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

/** The route the page asks for a release over every organization of the person. */
export const MINE = 'GET /v1/me/release-reviews';

/** Its answer to the request `target`: `entries` in the order of the hub, the grants those of `start_in`, each list
 *  paged by position. */
export function mine(entries: readonly (readonly [string, ReleaseReviews])[], target = '') {
  const query = new URLSearchParams(target.split('?')[1]);
  const from = Number(query.get('before') ?? '0');
  const end = from + Number(query.get('limit') ?? '10');
  const page = <T>(all: readonly T[]) => ({
    rows: all.slice(from, end),
    total: all.length,
    next: end < all.length ? String(end) : null,
  });
  const reviews = page(entries.map(([org_id, given]) => ({ org_id, ...given })));
  const places = page(entries.flatMap(([org_id, { start_in }]) => start_in.map((wg_id) => ({ org_id, wg_id }))));
  const part = query.get('part');
  if (part === 'reviews') return { part, reviews: reviews.rows, total: reviews.total, next_before: reviews.next };
  if (part === 'places') return { part, places: places.rows, total: places.total, next_before: places.next };
  return {
    reviews: reviews.rows,
    reviews_total: reviews.total,
    reviews_next_before: reviews.next,
    places: places.rows,
    places_total: places.total,
    places_next_before: places.next,
  };
}

/** The fields of an outdated result at the head `OLD`. */
export const OUTDATED = { state: 'outdated', head_sha: OLD, at: AT } as const;
