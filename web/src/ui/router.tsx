// Router (06-web.md section 2.4) built from the screens discovered at `src/ui/screens/<area>/routes.tsx` (each
// exports `routes: RouteObject[]`, ADR-027 section 4). The optional app shell `src/ui/shell/layout.tsx` (export
// `Layout`, renders an `<Outlet />`) wraps every screen. A route of a feature the hub has switched off is left out
// (`servedRoutes`, ADR-906 section 11).
import { type AgnosticRouteObject, createRouter, type RouterInit } from '@remix-run/router';
import type { ComponentType } from 'react';
import { UNSAFE_mapRouteProperties as mapRouteProperties } from 'react-router';
import { Outlet, type RouteObject } from 'react-router-dom';
import type { Profile } from '../core/org/unique-name';
import { collect, hasShape, isRecord, type ModuleMap } from '../core/registry';
import { type FeatureCheck, routeFeature } from '../core/work/features';
import { RouteError } from './app/RouteError';
import { createNamedHistory } from './history';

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
 * requested. A page behind two switches is a route of the first whose one child (`index`) names the second (the full
 * list of the organizations' KAS logins, `org_subscriptions` and `org_kas`): a route without an element of its own
 * whose children were all left out goes too, so its address is the not-found screen, never an empty page. A route
 * with an element of its own stays with the children that remain (also none), and so does a route registered with an
 * empty list of children. The full list of the KAS logins is the one registered route without an element of its own
 * (the router test pins this), so the rule changes no other route.
 */
export function servedRoutes(routes: readonly RouteObject[], enabled: FeatureCheck): RouteObject[] {
  const served: RouteObject[] = [];
  for (const route of routes) {
    const feature = routeFeature(route.handle);
    if (feature !== null && !enabled(feature)) continue;
    if (route.children === undefined) {
      served.push(route);
      continue;
    }
    const children = servedRoutes(route.children, enabled);
    const own = route.element != null || route.Component != null || route.lazy !== undefined;
    if (children.length === 0 && route.children.length > 0 && !own) continue;
    served.push({ ...route, children });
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

const noProfile = (): Profile => null;

/**
 * The router of the app: `createBrowserRouter` of React Router in its parts, because only so it takes a history of
 * ours, the one that shows the unique name of an organization in the address (`history.ts`, ADR-2813). `profile` is
 * the body of `GET /v1/me` as the store holds it.
 */
export function createAppRouter(routes: RouteObject[] = appRoutes(), profile: () => Profile = noProfile) {
  return createRouter({
    // both conversions: React Router's route is the router's own with the optional fields written as `| undefined`,
    // and `createBrowserRouter` hands over the same routes and the same function
    routes: routes as AgnosticRouteObject[],
    history: createNamedHistory(profile),
    mapRouteProperties: mapRouteProperties as NonNullable<RouterInit['mapRouteProperties']>,
    future: { ...ROUTER_FUTURE, v7_prependBasename: true },
  }).initialize();
}
