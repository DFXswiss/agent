// Task tab "People" (the DFX Work design): the people who take part in the task (`PeopleTab`).
import type { TaskTab } from '../../registries/task-tabs';
import { PeopleTab } from './PeopleTab';

// after "Costs", before "Whiteboard", as the prototype orders its tabs
export const tab: TaskTab = { id: 'people', order: 36, labelKey: 'task.tab.people', Component: PeopleTab };
