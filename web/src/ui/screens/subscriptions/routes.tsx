// The page "My subscriptions" (KOR-68, rule E-30): `/subscriptions`, the user's own, and its sub-page "Who used how
// much" (ADR-103), `/subscriptions/usage`; both loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const SubscriptionsScreen = lazyScreen(() => import('./SubscriptionsScreen'), 'SubscriptionsScreen');
const SubscriptionUsageScreen = lazyScreen(() => import('./SubscriptionUsageScreen'), 'SubscriptionUsageScreen');

export const routes: RouteObject[] = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/usage', element: <SubscriptionUsageScreen /> },
];
