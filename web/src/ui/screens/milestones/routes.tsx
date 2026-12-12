// The pages of milestones (ADR-1049 section 9), loaded lazily like the other screens. Every route names the feature
// `milestones` (ADR-906 section 11): while the hub has it off the router leaves them out, so their addresses show the
// not-found page and their chunk is never loaded. `new` and `all` stand before `:milestone`; the router ranks a static
// segment above a parameter anyway.
import type { RouteObject } from 'react-router-dom';
import { MILESTONE_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const MilestonesScreen = lazyScreen(() => import('./MilestonesScreen'), 'MilestonesScreen');
const MilestonesAllScreen = lazyScreen(() => import('./MilestonesScreen'), 'MilestonesAllScreen');
const MilestoneScreen = lazyScreen(() => import('./MilestoneScreen'), 'MilestoneScreen');
const MilestonePrsScreen = lazyScreen(() => import('./MilestoneScreen'), 'MilestonePrsScreen');
const MilestoneTasksScreen = lazyScreen(() => import('./MilestoneScreen'), 'MilestoneTasksScreen');
const MilestoneItemsScreen = lazyScreen(() => import('./MilestoneScreen'), 'MilestoneItemsScreen');
const NewMilestoneScreen = lazyScreen(() => import('./MilestoneForm'), 'NewMilestoneScreen');
const EditMilestoneScreen = lazyScreen(() => import('./MilestoneForm'), 'EditMilestoneScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/milestones', handle: MILESTONE_ROUTE, element: <MilestonesScreen /> },
  { path: '/o/:org/milestones/all', handle: MILESTONE_ROUTE, element: <MilestonesAllScreen /> },
  { path: '/o/:org/milestones/new', handle: MILESTONE_ROUTE, element: <NewMilestoneScreen /> },
  { path: '/o/:org/milestones/:milestone', handle: MILESTONE_ROUTE, element: <MilestoneScreen /> },
  { path: '/o/:org/milestones/:milestone/edit', handle: MILESTONE_ROUTE, element: <EditMilestoneScreen /> },
  { path: '/o/:org/milestones/:milestone/prs', handle: MILESTONE_ROUTE, element: <MilestonePrsScreen /> },
  { path: '/o/:org/milestones/:milestone/tasks', handle: MILESTONE_ROUTE, element: <MilestoneTasksScreen /> },
  { path: '/o/:org/milestones/:milestone/items', handle: MILESTONE_ROUTE, element: <MilestoneItemsScreen /> },
];
