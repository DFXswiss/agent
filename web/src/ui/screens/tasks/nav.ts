// Navigation entry of the task overview (KOR-32): the first page of the category "Tasks" (ADR-642), which stands
// directly below Home (order 10). A workgroup's task list (`/o/:org/w/:wg`) is a page of it as well, and so are the
// sub-pages of the two full lists (ADR-796).
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'tasks',
    order: 15,
    to: '/o/:org/tasks',
    labelKey: 'shell.page.tasks',
    category: 'work',
    also: ['/o/:org/tasks/all', '/o/:org/w/:wg', '/o/:org/w/:wg/all'],
  },
];
