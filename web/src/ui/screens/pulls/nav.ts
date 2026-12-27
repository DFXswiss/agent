// Navigation entry "Pull Requests" (KOR-48; the one entry of the owner's decision of 2026-12-19): a page of the
// category "Tasks" (ADR-642), after the task overview. Its landing page is the organization's open pull request
// overview (`/o/:org/pulls`, ADR-1516), with every repository and one repository's open pull requests below it; the
// pages of a workgroup (`/o/:org/w/:wg/pulls`), their full lists (ADR-796), every responsible person of their pull
// requests older than 24 hours (PR-STALE-BY-PERSON) and their merged pull requests whose reviews or fixes are pending
// (ADR-1153) and the person's approval keys of a production release (ADR-1821) are secondary routes of the same entry,
// and so are the former addresses of the overview, which lead here.
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'pulls',
    order: 20,
    to: '/o/:org/pulls',
    labelKey: 'pullnav.nav',
    category: 'work',
    also: [
      '/o/:org/pulls/open',
      '/o/:org/pulls/repos',
      '/o/:org/pulls/repos/:owner/:name',
      '/o/:org/open-pulls',
      '/o/:org/open-pulls/all',
      '/o/:org/w/:wg/pulls',
      '/o/:org/pulls/all',
      '/o/:org/w/:wg/pulls/all',
      '/o/:org/pulls/people',
      '/o/:org/w/:wg/pulls/people',
      '/o/:org/pulls/obligations',
      '/o/:org/w/:wg/pulls/obligations',
      '/o/:org/w/:wg/pulls/release-keys',
    ],
  },
];
