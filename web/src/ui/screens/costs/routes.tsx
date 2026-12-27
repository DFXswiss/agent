// The cost monitoring of an organization (ADR-1010, 06-web.md section 9.3): the overview `/o/:org/costs`, every
// person `/o/:org/costs/people`, one person `/o/:org/costs/people/:user` with every task `.../tasks` and every
// model `.../models` of that person, every task of the period `/o/:org/costs/tasks` and every model of the token costs
// `/o/:org/costs/models`. Each route belongs to the feature `cost_monitoring` (`COST_ROUTE`): while the
// hub has it off, the router leaves them out and their chunk is never loaded.
//
// The AI value overview (ADR-1164, 06-web.md section 9.3a) below the same path: the overview `/o/:org/costs/value`,
// every task `/o/:org/costs/value/tasks`, every person `/o/:org/costs/value/people`, every model
// `/o/:org/costs/value/models`, the assumptions with the prices per tier `/o/:org/costs/value/assumptions` and the
// counted subscriptions with their tiers `/o/:org/costs/value/subscriptions`. Each belongs to the feature `ai_value`
// (`AI_VALUE_ROUTE`), not to `cost_monitoring`: either is served alone.
import type { RouteObject } from 'react-router-dom';
import { AI_VALUE_ROUTE, COST_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const CostsScreen = lazyScreen(() => import('./CostsScreen'), 'CostsScreen');
const CostsPeopleScreen = lazyScreen(() => import('./CostsPeopleScreen'), 'CostsPeopleScreen');
const CostsPersonScreen = lazyScreen(() => import('./CostsPersonScreen'), 'CostsPersonScreen');
const CostsPersonTasksScreen = lazyScreen(() => import('./CostsPersonTasksScreen'), 'CostsPersonTasksScreen');
const CostsTasksScreen = lazyScreen(() => import('./CostsTasksScreen'), 'CostsTasksScreen');
const CostsModelsScreen = lazyScreen(() => import('./CostsModelsScreen'), 'CostsModelsScreen');
const CostsPersonModelsScreen = lazyScreen(() => import('./CostsPersonModelsScreen'), 'CostsPersonModelsScreen');
const ValueScreen = lazyScreen(() => import('./value/ValueScreen'), 'ValueScreen');
const ValueTasksScreen = lazyScreen(() => import('./value/ValueLists'), 'ValueTasksScreen');
const ValuePeopleScreen = lazyScreen(() => import('./value/ValueLists'), 'ValuePeopleScreen');
const ValueModelsScreen = lazyScreen(() => import('./value/ValueLists'), 'ValueModelsScreen');
const ValueAssumptionsScreen = lazyScreen(() => import('./value/ValueAssumptionsScreen'), 'ValueAssumptionsScreen');
const ValueSubscriptionsScreen = lazyScreen(
  () => import('./value/ValueSubscriptionsScreen'),
  'ValueSubscriptionsScreen',
);

export const routes: RouteObject[] = [
  { path: '/o/:org/costs', element: <CostsScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/people', element: <CostsPeopleScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/people/:user', element: <CostsPersonScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/people/:user/tasks', element: <CostsPersonTasksScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/tasks', element: <CostsTasksScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/models', element: <CostsModelsScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/people/:user/models', element: <CostsPersonModelsScreen />, handle: COST_ROUTE },
  { path: '/o/:org/costs/value', element: <ValueScreen />, handle: AI_VALUE_ROUTE },
  { path: '/o/:org/costs/value/tasks', element: <ValueTasksScreen />, handle: AI_VALUE_ROUTE },
  { path: '/o/:org/costs/value/people', element: <ValuePeopleScreen />, handle: AI_VALUE_ROUTE },
  { path: '/o/:org/costs/value/models', element: <ValueModelsScreen />, handle: AI_VALUE_ROUTE },
  { path: '/o/:org/costs/value/assumptions', element: <ValueAssumptionsScreen />, handle: AI_VALUE_ROUTE },
  { path: '/o/:org/costs/value/subscriptions', element: <ValueSubscriptionsScreen />, handle: AI_VALUE_ROUTE },
];
