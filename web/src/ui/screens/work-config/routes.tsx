// The organization's configuration of work management (ADR-906 sections 1, 2 and 10; work package WM-19a): the issue
// types `/o/:org/settings/issue-types` and the resolutions `/o/:org/settings/resolutions`, each with its full list.
// Every route is one of work management (`WORK_ROUTE`): while the hub has it off the router leaves them out and their
// addresses show the not-found page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const IssueTypesScreen = lazyScreen(() => import('./IssueTypesScreen'), 'IssueTypesScreen');
const IssueTypesAllScreen = lazyScreen(() => import('./IssueTypesScreen'), 'IssueTypesAllScreen');
const ResolutionsScreen = lazyScreen(() => import('./ResolutionsScreen'), 'ResolutionsScreen');
const ResolutionsAllScreen = lazyScreen(() => import('./ResolutionsScreen'), 'ResolutionsAllScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/settings/issue-types', element: <IssueTypesScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/settings/issue-types/all', element: <IssueTypesAllScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/settings/resolutions', element: <ResolutionsScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/settings/resolutions/all', element: <ResolutionsAllScreen />, handle: WORK_ROUTE },
];
