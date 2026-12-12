// The cost monitoring of an organization (ADR-1010, 06-web.md section 9.3): the overview `/o/:org/costs`, every
// person `/o/:org/costs/people`, one person's tasks `/o/:org/costs/people/:user`, every task of the period
// `/o/:org/costs/tasks` and every model of the token costs `/o/:org/costs/models`. Each route belongs to the feature
// `cost_monitoring` (`COST_ROUTE`): while the hub has it off, the router leaves them out and their chunk is never
// loaded.
import type { RouteObject } from 'react-router-dom';
import { COST_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const CostsScreen = lazyScreen(() => import('./CostsScreen'), 'CostsScreen');
const CostsPeopleScreen = lazyScreen(() => import('./CostsPeopleScreen'), 'CostsPeopleScreen');
const CostsPersonScreen = lazyScreen(() => import('./CostsPersonScreen'), 'CostsPersonScreen');
const CostsTasksScreen = lazyScreen(() => import('./CostsTasksScreen'), 'CostsTasksScreen');
const CostsModelsScreen = lazyScreen(() => import('./CostsModelsScreen'), 'CostsModelsScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/costs', element: <CostsScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/people', element: <CostsPeopleScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/people/:user', element: <CostsPersonScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/tasks', element: <CostsTasksScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/models', element: <CostsModelsScreen />, handle: COST_ROUTE },
];
