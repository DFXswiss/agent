// Navigation entry of the list of topics (ADR-906 section 10; work package WM-18): a page of the category "Tasks"
// beside the task overview, current on every page below it - its full list and the shell of an open topic with its
// views. Hidden while the hub has work management off, and for a reader whose verified log gives no right on the active
// organization's scope (invariant 16: such a reader has no topic, and the support pages get no page of work management).
import type { StoreState } from '../../../core/store/store';
import { workManagementOff } from '../../../core/work/features';
import { orgScope } from '../../../core/work/names';
import type { NavEntry } from '../../nav';

/** `hidden` of the entry (module comment). */
export function topicsHidden(state: StoreState): boolean {
  const org = state.session.activeOrg;
  return workManagementOff(state) || (org !== null && orgScope(org)(state) === 'none');
}

export const nav: NavEntry[] = [
  {
    id: 'topics',
    // beside the task overview (order 15, `tasks` before `topics`), before the entries after it
    order: 15,
    to: '/o/:org/topics',
    labelKey: 'shell.page.topics',
    category: 'work',
    nested: true,
    hidden: topicsHidden,
  },
];
