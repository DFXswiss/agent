// The full list of the children (`/o/:org/t/:task/children`, WM-08) is a route of work management: while the hub has
// the feature off - switched off, an older hub, no configuration - the task screen registers exactly the routes it
// registered before work management (develop at 1ae552d4), and the address falls to the not-found page.
import { render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { featureCheck } from '../../../src/core/work/features';
import { appRoutes, PROVIDER_FUTURE, ROUTER_FUTURE, screenRoutes } from '../../../src/ui/router';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import switchedOff from '../../../../contracts/fixtures/api/config.response/valid/features-off.json';
import switchedOn from '../../../../contracts/fixtures/api/config.response/valid/features-on.json';

const taskScreen = import.meta.glob('../../../src/ui/screens/task/routes.tsx', { eager: true });
const notFound = import.meta.glob('../../../src/ui/screens/notfound/routes.tsx', { eager: true });

/** The routes of the task screen on develop before WM-08, in their order. */
const BEFORE = [
  '/o/:org/t/:task',
  '/o/:org/t/:task/pulls',
  '/o/:org/t/:task/pulls/linked',
  '/o/:org/t/:task/ci',
  '/o/:org/t/:task/ci/checks',
  '/o/:org/t/:task/ci/waiting',
  '/o/:org/t/:task/links',
  '/o/:org/t/:task/fields',
  '/o/:org/t/:task/labels',
  '/o/:org/t/:task/queue',
  '/o/:org/t/:task/operations',
  '/o/:org/t/:task/operations/:operation/result',
  '/o/:org/t/:task/sessions',
  '/o/:org/t/:task/charges',
  '/o/:org/t/:task/charges/people',
  '/o/:org/t/:task/consumption/sessions',
  '/o/:org/t/:task/consumption/machines',
  '/o/:org/t/:task/sessions/:session/record',
  '/o/:org/t/:task/sessions/:session/files',
  '/o/:org/t/:task/people',
  '/o/:org/t/:task/history',
  '/o/:org/t/:task/whiteboard',
  '/o/:org/t/:task/whiteboard/:entry/history',
];

describe('the route of the children while work management is off (WM-08)', () => {
  it.each([
    ['switched off', switchedOff],
    ['an older hub', older],
    ['no configuration', null],
  ])('registers exactly the routes of the task screen as before: %s', (_name, config) => {
    expect(screenRoutes(taskScreen, featureCheck(config)).map((route) => route.path)).toEqual(BEFORE);
  });

  it('serves the full lists of the children, the watchers, the work logs, the rule runs and the to-dos only while their feature is on', () => {
    expect(screenRoutes(taskScreen, featureCheck(switchedOn)).map((route) => route.path)).toEqual([
      ...BEFORE,
      '/o/:org/t/:task/children',
      // WM-17: the full lists of the watchers and of the work logs
      '/o/:org/t/:task/watchers',
      '/o/:org/t/:task/worklogs',
      // WM-15b: the full list of the runs of the rules on the task
      '/o/:org/t/:task/rule-runs',
      // the full to-do list of a task, a route of the switch `task_todos`
      '/o/:org/t/:task/todos',
    ]);
  });

  it.each(['watchers', 'worklogs', 'rule-runs', 'todos'])(
    'shows the not-found page at the address of the %s while off',
    (page) => {
      const routes = appRoutes({ ...taskScreen, ...notFound }, {}, featureCheck(switchedOff));
      const router = createMemoryRouter(routes, { initialEntries: [`/o/o1/t/t1/${page}`], future: ROUTER_FUTURE });
      render(<RouterProvider router={router} future={PROVIDER_FUTURE} />);
      expect(router.state.matches.at(-1)?.route.path).toBe('*');
      expect(screen.getByTestId('notfound.title')).toHaveTextContent('Page not found');
      router.dispose();
    },
  );

  it('shows the not-found page at the address of the children while the feature is off', () => {
    const routes = appRoutes({ ...taskScreen, ...notFound }, {}, featureCheck(switchedOff));
    const router = createMemoryRouter(routes, { initialEntries: ['/o/o1/t/t1/children'], future: ROUTER_FUTURE });
    render(<RouterProvider router={router} future={PROVIDER_FUTURE} />);
    expect(router.state.matches.at(-1)?.route.path).toBe('*');
    expect(screen.getByTestId('notfound.title')).toHaveTextContent('Page not found');
    expect(screen.queryByTestId('task.children.page')).toBeNull();
    router.dispose();
  });
});
