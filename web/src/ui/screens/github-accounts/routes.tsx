// Company GitHub accounts of an organization (ADR-078, 06-web.md section 8.1), route `/o/:org/github` with its list page
// `/o/:org/github/all`, loaded lazily like the other screens (06-web.md section 12.2).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const CompanyAccountsScreen = lazyScreen(() => import('./CompanyAccountsScreen'), 'CompanyAccountsScreen');
const CompanyAccountsAllScreen = lazyScreen(() => import('./CompanyAccountsAllScreen'), 'CompanyAccountsAllScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/github', element: <CompanyAccountsScreen /> },
  { path: '/o/:org/github/all', element: <CompanyAccountsAllScreen /> },
];
