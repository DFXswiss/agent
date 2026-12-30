// The addresses of the one page "Pull Requests" (ADR-1516 section 9, the feature `pulls_one_page`): `/o/:org/pulls`
// with the chosen workgroup in the query `wg` (absent: the default workgroup), the page's other choices in the query
// as they are (the responsible person, the filters and the order of the list) and the section to show in the
// fragment (`#list`, `#people`, `#obligations`, `#repos`, `#open`: every open pull request), before the search text
// the fragment may hold (`q`, D-796-4). The former landing page of a workgroup leads here with its query, and the way
// back of each list page to its section (`onePageAddress`). What an address without a person or an age means is said in
// `core/pulls/filters.ts`.

/** The key of the chosen workgroup in the address of the one page. */
export const WG_KEY = 'wg';
/** The key of the filter "No task" of every open pull request (`EveryOpenPull`), which stands on the page only while no
 *  person is chosen; `filters.ts` reads it as well. */
export const TASK_KEY = 'otask';
/** The key of the filter "Repository" of every open pull request. */
export const REPO_KEY = 'orepo';

/** The sections of the one page an address can lead to: the id of each section's element. */
export const SECTIONS = ['people', 'repos', 'open', 'list', 'obligations'] as const;
export type Section = (typeof SECTIONS)[number];

/** The one page of `org` with the query `search` (`?a=b` or ''), its workgroup set to `wg` (null leaves the query's),
 *  and the fragment `hash` led by `section` (a section named in `hash` before is left out). */
export function onePageAddress(
  org: string,
  wg: string | null,
  search: string,
  hash: string,
  section: Section | null,
): string {
  const query = new URLSearchParams(search.replace(/^\?/, ''));
  if (wg !== null) query.set(WG_KEY, wg);
  const fragment = new URLSearchParams(hash.replace(/^#/, ''));
  for (const name of SECTIONS) fragment.delete(name);
  const rest = fragment.toString();
  const tail = [...(section === null ? [] : [section]), ...(rest === '' ? [] : [rest])].join('&');
  const text = query.toString();
  return `/o/${encodeURIComponent(org)}/pulls${text === '' ? '' : `?${text}`}${tail === '' ? '' : `#${tail}`}`;
}

/** The section the fragment `hash` leads to, null for none. */
export function sectionOf(hash: string): Section | null {
  const fragment = new URLSearchParams(hash.replace(/^#/, ''));
  return SECTIONS.find((name) => fragment.has(name)) ?? null;
}
