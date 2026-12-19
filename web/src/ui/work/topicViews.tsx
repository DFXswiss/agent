// The views of an open topic (ADR-906 section 10, "Sidebar"; work package WM-18): the one registry the topic shell, the
// sidebar and the page bar of a phone read. A package that builds a view of a topic - the board (WM-20), the backlog
// (WM-21), the timeline (WM-22), the reports (WM-13), the settings (WM-19), the automation of a topic (WM-15) - adds a
// file `src/ui/screens/<area>/topic-views.ts` that exports `topicViews: TopicView[]` (ADR-027 section 4: a package adds
// a file at a registration point and never edits a shared list). Each view names
// - `path`: its one segment below `/o/:org/topics/:topic` (lower-case letters, digits and dashes); `''` is the topic's
//   summary, the shell's index, which WM-18 registers itself;
// - `labelKey`: the message key of its label in the sidebar and the page bar, a key of the area `worknav`
//   (`core/i18n/lazy/worknav.<locale>.json`, which the shell loads), so a label never waits for its view's chunk;
// - `Screen`: the screen, loaded on first use (`lazyScreen`); it reads the topic through `useTopicView` of
//   `screens/topics/context.ts` and renders its own page (`Page`), as every screen does;
// - `feature` (optional): the feature switch the view belongs to beside work management, for a view that ships behind
//   a switch of its own; the router leaves a view of a switched-off feature out (`servedRoutes`) and the navigation
//   hides it (`servedViews`).
// The order of the views is `order`, then `id`; a path used twice and a path out of form stop the app at its start, as
// every malformed registration does (`core/registry.ts`).
import type { RouteObject } from 'react-router-dom';
import { collect, hasShape, type ModuleMap, type Ordered, ordered } from '../../core/registry';
import { type FeatureCheck, WORK_MANAGEMENT } from '../../core/work/features';
import type { ComponentType } from 'react';

export interface TopicView extends Ordered {
  /** The segment below `/o/:org/topics/:topic`; `''` is the summary (module comment). */
  readonly path: string;
  /** The message key of its label, of the area `worknav`. */
  readonly labelKey: string;
  /** The screen, loaded on first use. */
  readonly Screen: ComponentType;
  /** A feature switch of its own beside work management. */
  readonly feature?: string;
}

/** A segment of a view's path: lower-case letters, digits and dashes, starting with a letter (or `''`: the summary). */
export const VIEW_PATH_RE = /^(?:[a-z][a-z0-9-]{0,31})?$/;

/** Segments below a topic that are no view's: the full list of the topics is a sibling route, never a view. */
const RESERVED: readonly string[] = ['all'];

const viewModules: ModuleMap = import.meta.glob('../screens/*/topic-views.ts', { eager: true });

const isViewList = (value: unknown): value is TopicView[] =>
  Array.isArray(value) &&
  value.every(
    (view) =>
      hasShape(view, { id: 'string', order: 'number', path: 'string', labelKey: 'string', Screen: 'component' }) &&
      ((view as { feature?: unknown }).feature === undefined ||
        typeof (view as { feature?: unknown }).feature === 'string'),
  );

/** The registered views of a topic in their order (module comment); throws for a malformed registration. */
export function topicViews(modules: ModuleMap = viewModules): TopicView[] {
  const views = ordered(collect(modules, 'topicViews', isViewList).flatMap((entry) => entry.value));
  const paths = new Set<string>();
  for (const view of views) {
    if (!VIEW_PATH_RE.test(view.path) || RESERVED.includes(view.path)) {
      throw new Error(`topic view "${view.id}": the path "${view.path}" is no segment of a view`);
    }
    if (paths.has(view.path)) throw new Error(`topic view "${view.id}": the path "${view.path}" is taken`);
    paths.add(view.path);
  }
  return views;
}

/** The feature of a view: its own, else work management. */
export const viewFeature = (view: TopicView): string => view.feature ?? WORK_MANAGEMENT;

/** The views the hub serves: every view whose feature is on (work management itself is the shell's condition). */
export const servedViews = (views: readonly TopicView[], enabled: FeatureCheck): TopicView[] =>
  views.filter((view) => enabled(viewFeature(view)));

/** The child routes of the topic shell: the summary as its index, every other view under its segment, each with its
 *  feature as its `handle`, so the router leaves a view of a switched-off feature out (`servedRoutes`). */
export function topicViewRoutes(views: readonly TopicView[]): RouteObject[] {
  return views.map(({ path, Screen, ...view }): RouteObject => {
    const handle = { feature: viewFeature({ path, Screen, ...view }) };
    return path === '' ? { index: true, element: <Screen />, handle } : { path, element: <Screen />, handle };
  });
}

/** The address of a view of a topic (the summary without a segment). */
export function topicPath(org: string, topic: string, path = ''): string {
  const base = `/o/${encodeURIComponent(org)}/topics/${encodeURIComponent(topic)}`;
  return path === '' ? base : `${base}/${path}`;
}

/** The view `pathname` shows below a topic, or null outside a topic (the segment after the topic's ID). */
export function currentView(pathname: string, views: readonly TopicView[]): TopicView | null {
  const found = /^\/o\/[^/]+\/topics\/[^/]+(?:\/([^/]*))?\/?$/.exec(pathname);
  if (found === null) return null;
  const segment = found[1] ?? '';
  return views.find((view) => view.path === segment) ?? null;
}
