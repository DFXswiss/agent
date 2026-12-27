// Credit and usage of an organization (12-billing.md section 9, ADR-062 section 7), route `/o/:org/billing`: a page of
// the category "Organization" (ADR-642), formerly the settings section `/settings#billing`, which leads here; below it
// the list pages of its cards.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const BillingPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'BillingPage');

const BillingCreditsScreen = lazyScreen(() => import('./BillingLists'), 'BillingCreditsScreen');
const BillingDaysScreen = lazyScreen(() => import('./BillingLists'), 'BillingDaysScreen');
const BillingWorkgroupsScreen = lazyScreen(() => import('./BillingLists'), 'BillingWorkgroupsScreen');
const BillingPeopleScreen = lazyScreen(() => import('./BillingLists'), 'BillingPeopleScreen');
const BillingPricesScreen = lazyScreen(() => import('./BillingLists'), 'BillingPricesScreen');
const MarketPricesScreen = lazyScreen(() => import('./BillingLists'), 'MarketPricesScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/billing', element: <BillingPage /> },
  { path: '/o/:org/billing/credits', element: <BillingCreditsScreen /> },
  { path: '/o/:org/billing/days', element: <BillingDaysScreen /> },
  { path: '/o/:org/billing/workgroups', element: <BillingWorkgroupsScreen /> },
  { path: '/o/:org/billing/people', element: <BillingPeopleScreen /> },
  { path: '/o/:org/billing/prices', element: <BillingPricesScreen /> },
  { path: '/o/:org/billing/market-prices', element: <MarketPricesScreen /> },
];
