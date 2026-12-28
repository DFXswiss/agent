// The category "AI subscriptions" ("KI-Abos", KOR-68, rule E-30, ADR-642): the overview "My subscriptions"
// `/subscriptions`, the user's own, with the list of all of them `/subscriptions/all`, those of the
// organizations that need an admin `/subscriptions/orgs` (ADR-1892), the organizations that hold a task by its
// urgency `/subscriptions/paused` (ADR-1148) and the page "Refusals and limits" of one own subscription
// `/subscriptions/limits/:subscription` (SUB-LIMITS), its page "Who used how much" (ADR-103), `/subscriptions/usage`,
// with its full list `/subscriptions/usage/all`, the page of one subscription `/subscriptions/usage/:subscription` and
// the sessions of one person on it `/subscriptions/usage/:subscription/people/:person` (calm pages, ADR-796: a full
// list is a sub-page of its landing page), and the pages of the settings registry "Manage subscriptions"
// (`/subscriptions/manage`, with its full list `/subscriptions/manage/all`) and "Model access"
// (`/subscriptions/access`, with the full list of the organizations' KAS logins `/subscriptions/access/kas`); all
// loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { ORG_KAS_ROUTE, ORG_SUBSCRIPTIONS_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const SubscriptionsScreen = lazyScreen(() => import('./SubscriptionsScreen'), 'SubscriptionsScreen');
const SubscriptionsAllScreen = lazyScreen(() => import('./SubscriptionsAllScreen'), 'SubscriptionsAllScreen');
const OrgSubscriptionsScreen = lazyScreen(() => import('./OrgSubscriptionsScreen'), 'OrgSubscriptionsScreen');
const SubscriptionUsageScreen = lazyScreen(() => import('./SubscriptionUsageScreen'), 'SubscriptionUsageScreen');
const SubscriptionUsagePeopleScreen = lazyScreen(
  () => import('./SubscriptionUsageScreen'),
  'SubscriptionUsagePeopleScreen',
);
const SubscriptionUsageAllScreen = lazyScreen(() => import('./SubscriptionUsageScreen'), 'SubscriptionUsageAllScreen');
const SubscriptionUsageDetailScreen = lazyScreen(
  () => import('./SubscriptionUsageScreen'),
  'SubscriptionUsageDetailScreen',
);
const SubscriptionUsageSessionsScreen = lazyScreen(
  () => import('./SubscriptionUsageScreen'),
  'SubscriptionUsageSessionsScreen',
);
const UrgencyHoldsScreen = lazyScreen(() => import('./UrgencyHoldsScreen'), 'UrgencyHoldsScreen');
const SubscriptionLimitsScreen = lazyScreen(() => import('./SubscriptionLimitsScreen'), 'SubscriptionLimitsScreen');
const ManagePage = lazyScreen(() => import('../../settings/SettingsScreen'), 'ManagePage');
const SubscriptionManagerAll = lazyScreen(
  () => import('../../subscriptions/SubscriptionManager'),
  'SubscriptionManagerAll',
);
const AccessPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'AccessPage');
const OrgKasAllPage = lazyScreen(() => import('../../settings/sections/credentials/OrgKas'), 'OrgKasAllPage');

export const routes: RouteObject[] = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
  // behind the switch `org_subscriptions`: off, the address is the not-found page
  { path: '/subscriptions/orgs', element: <OrgSubscriptionsScreen />, handle: ORG_SUBSCRIPTIONS_ROUTE },
  { path: '/subscriptions/paused', element: <UrgencyHoldsScreen /> },
  { path: '/subscriptions/limits/:subscription', element: <SubscriptionLimitsScreen /> },
  { path: '/subscriptions/usage', element: <SubscriptionUsageScreen /> },
  { path: '/subscriptions/usage/people', element: <SubscriptionUsagePeopleScreen /> },
  { path: '/subscriptions/usage/all', element: <SubscriptionUsageAllScreen /> },
  { path: '/subscriptions/usage/:subscription', element: <SubscriptionUsageDetailScreen /> },
  { path: '/subscriptions/usage/:subscription/people/:person', element: <SubscriptionUsageSessionsScreen /> },
  { path: '/subscriptions/manage', element: <ManagePage /> },
  { path: '/subscriptions/manage/all', element: <SubscriptionManagerAll /> },
  { path: '/subscriptions/access', element: <AccessPage /> },
  // behind two switches: `org_subscriptions` (the admin's organizations) and `org_kas`; with either off the address is
  // the not-found page and the chunk is never loaded (`servedRoutes`)
  {
    path: '/subscriptions/access/kas',
    handle: ORG_SUBSCRIPTIONS_ROUTE,
    children: [{ index: true, element: <OrgKasAllPage />, handle: ORG_KAS_ROUTE }],
  },
];
