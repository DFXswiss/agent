// Credit and usage of an organization (12-billing.md section 9, ADR-062 section 7), route `/o/:org/billing`: a page of
// the category "Organization" (ADR-642), formerly the settings section `/settings#billing`, which leads here.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const BillingPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'BillingPage');

export const routes: RouteObject[] = [{ path: '/o/:org/billing', element: <BillingPage /> }];
