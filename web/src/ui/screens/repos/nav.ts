// Navigation entry of the repository overview (ADR-1035 section 7, ADR-1137 section 7): a page of the category
// "Tasks" (ADR-642), after the pull requests; no feature switch (ADR-1137 section 9 retired `repo_overview`).
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'repos',
    order: 22,
    to: '/o/:org/repos',
    labelKey: 'shell.page.repos',
    category: 'work',
    nested: true,
  },
];
