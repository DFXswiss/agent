// Volume gate (ADR-086 §4): signing in (passkey unlock after a page load) as an admin of the volume org until its home
// screen is usable – the unlock verifies the org's log (members, devices, invitations at volume) and loads the views'
// first pages.
import { measure } from './budget.ts';
import { orgPath, test } from './fixtures.ts';
import { knownGap } from './gaps.ts';

export const COVERS = ['flow:unlock'];

test('flow:unlock', async ({ volume }, info) => {
  knownGap(info, 'flow:unlock');
  // Home: the organization card with the hub's numbers of its task states, which count the idle volume tasks
  const since = await volume.open(orgPath(volume.data));
  const page = volume.page;
  await measure(page, info, 'flow:unlock', {
    since,
    ready: page.getByTestId('home.org-card.tiles').locator('button:not([data-count=""])').first(),
    // "New task with agent": the one control of the start page that opens the composer (closed while the org has tasks)
    primary: page.getByTestId('home.new.toggle'),
  });
});
