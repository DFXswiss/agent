// Navigation entry of the "Pull requests" view (KOR-48): a page of the category "Tasks" (ADR-642), after the task
// overview; the view of a workgroup (`/o/:org/w/:wg/pulls`) is the same page, and so are the sub-pages of their full
// lists (ADR-796), of every responsible person of their pull requests older than 24 hours (PR-STALE-BY-PERSON) and of
// their merged pull requests whose reviews or fixes are pending (ADR-1153).
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'pulls',
    order: 20,
    to: '/o/:org/pulls',
    labelKey: 'pullnav.nav',
    category: 'work',
    also: [
      '/o/:org/w/:wg/pulls',
      '/o/:org/pulls/all',
      '/o/:org/w/:wg/pulls/all',
      '/o/:org/pulls/people',
      '/o/:org/w/:wg/pulls/people',
      '/o/:org/pulls/obligations',
      '/o/:org/w/:wg/pulls/obligations',
    ],
  },
];
