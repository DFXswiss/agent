// The category "AI subscriptions" ("KI-Abos", KOR-68, rule E-30, ADR-642): the overview "My subscriptions"
// `/subscriptions`, the user's own, its page "Who used how much" (ADR-103), `/subscriptions/usage`, and the pages of
// the settings registry "Manage subscriptions" (`/subscriptions/manage`) and "Model access" (`/subscriptions/access`);
// all loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const SubscriptionsScreen = lazyScreen(() => import('./SubscriptionsScreen'), 'SubscriptionsScreen');
const SubscriptionUsageScreen = lazyScreen(() => import('./SubscriptionUsageScreen'), 'SubscriptionUsageScreen');
const ManagePage = lazyScreen(() => import('../../settings/SettingsScreen'), 'ManagePage');
const AccessPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'AccessPage');

export const routes: RouteObject[] = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/usage', element: <SubscriptionUsageScreen /> },
  { path: '/subscriptions/manage', element: <ManagePage /> },
  { path: '/subscriptions/access', element: <AccessPage /> },
];
