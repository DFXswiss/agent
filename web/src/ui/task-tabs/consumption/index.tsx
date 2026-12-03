// Task tab "Consumption" (06-web.md section 5.2c, ADR-477): what the task has consumed (`ConsumptionTab`).
import type { TaskTab } from '../../registries/task-tabs';
import { ConsumptionTab } from './ConsumptionTab';

export const tab: TaskTab = { id: 'consumption', order: 34, labelKey: 'consumption.tab', Component: ConsumptionTab };
