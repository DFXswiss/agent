// Router (06-web.md section 2.4) built from the screens discovered at `src/ui/screens/<area>/routes.tsx` (each
// exports `routes: RouteObject[]`, ADR-027 section 4). The optional app shell `src/ui/shell/layout.tsx` (export
// `Layout`, renders an `<Outlet />`) wraps every screen. A route of a feature the hub has switched off is left out
// (`servedRoutes`, ADR-906 section 11).
import type { ComponentType } from 'react';
import { createBrowserRouter, Outlet, type RouteObject } from 'react-router-dom';
import { collect, hasShape, isRecord, type ModuleMap } from '../core/registry';
import { type FeatureCheck, routeFeature } from '../core/work/features';
import { RouteError } from './app/RouteError';

const screenModules: ModuleMap = import.meta.glob('./screens/*/routes.tsx', { eager: true });
const layoutModules: ModuleMap = import.meta.glob('./shell/layout.tsx', { eager: true });

const isRouteList = (value: unknown): value is RouteObject[] => Array.isArray(value) && value.every(isRecord);
const isLayout = (value: unknown): value is ComponentType => hasShape({ value }, { value: 'component' });

/** React Router v7 behaviour, opted in now so that the upgrade changes nothing. */
export const ROUTER_FUTURE = {
  v7_relativeSplatPath: true,
  v7_fetcherPersist: true,
  v7_normalizeFormMethod: true,
  v7_partialHydration: true,
  v7_skipActionErrorRevalidation: true,
} as const;
export const PROVIDER_FUTURE = { v7_startTransition: true } as const;

/** Every feature on: the route list as the screens registered it (the tests that list every route). */
const everyFeature: FeatureCheck = () => true;

/**
 * `routes` without the routes of a feature that is off, at every level. A route names its feature in its `handle`
 * (`handle: WORK_ROUTE`, `core/work/features.ts`); a route without one always stays. A route that is left out does
 * not exist for the router: its address falls through to the not-found screen (route `*`) and its lazy chunk is never
 * requested.
 */
export function servedRoutes(routes: readonly RouteObject[], enabled: FeatureCheck): RouteObject[] {
  const served: RouteObject[] = [];
  for (const route of routes) {
    const feature = routeFeature(route.handle);
    if (feature !== null && !enabled(feature)) continue;
    served.push(route.children === undefined ? route : { ...route, children: servedRoutes(route.children, enabled) });
  }
  return served;
}

export function screenRoutes(modules: ModuleMap = screenModules, enabled: FeatureCheck = everyFeature): RouteObject[] {
  return servedRoutes(
    collect(modules, 'routes', isRouteList).flatMap((entry) => entry.value),
    enabled,
  );
}

/** The routes of the app inside its layout; `enabled` is the hub's answer per feature (`servedRoutes`). */
export function appRoutes(
  screens: ModuleMap = screenModules,
  layouts: ModuleMap = layoutModules,
  enabled: FeatureCheck = everyFeature,
): RouteObject[] {
  const Layout = collect(layouts, 'Layout', isLayout)[0]?.value ?? Outlet;
  return [{ element: <Layout />, errorElement: <RouteError />, children: screenRoutes(screens, enabled) }];
}

export function createAppRouter(routes: RouteObject[] = appRoutes()) {
  return createBrowserRouter(routes, { future: ROUTER_FUTURE });
}
