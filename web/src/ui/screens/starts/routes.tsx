// "Who started whom" of an organization (ADR-715): `/o/:org/starts`, with `?task=<id>` the tree of one task; loaded
// lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const StartsScreen = lazyScreen(() => import('./StartsScreen'), 'StartsScreen');

export const routes: RouteObject[] = [{ path: '/o/:org/starts', element: <StartsScreen /> }];
