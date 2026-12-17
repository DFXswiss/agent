// Volume gate (ADR-086 §4): the session detail of the volume task's main session – its chat (the text protocol of the
// session, the default tab, KONZEPT E-46) and its subagents (a chain deeper than the hub's limit, 31 children).
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';
import { knownGap } from './gaps.ts';

export const COVERS = [
  'route:/o/:org/s/:session',
  'session:chat',
  'list:session.chat',
  'session:children',
  'list:session.graph',
];

test('route:/o/:org/s/:session', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/s/:session',
    path: orgPath(volume.data, `/s/${volume.data.big_session}`),
    // the chat (default tab) with its newest page loaded
    ready: (page) => page.getByTestId('chat.item').first(),
    primary: (page) => page.getByTestId('session.tabs.children'),
    also: ['session:chat', 'list:session.chat'],
  });
});

// the card "Sessions" opened with "Show all": the whole tree of the volume task's sessions, windowed
test('list:session.graph', async ({ volume }, info) => {
  await volume.open(orgPath(volume.data, `/s/${volume.data.big_session}`));
  const page = volume.page;
  await page.getByTestId('session.graph.toggle').click({ timeout: 60_000 });
  await measureHere(volume, info, Date.now(), {
    id: 'list:session.graph',
    ready: () => page.getByTestId('session.graph.item').first(),
    primary: () => page.getByTestId('session.graph.item').first().getByRole('link'),
  });
});

test('session:children', async ({ volume }, info) => {
  knownGap(info, 'session:children');
  await volume.open(orgPath(volume.data, `/s/${volume.data.big_session}`));
  const page = volume.page;
  await page.getByTestId('session.tabs.children').click({ timeout: 60_000 });
  await measureHere(volume, info, Date.now(), {
    id: 'session:children',
    ready: () => page.getByTestId('session.child').first(),
    primary: () => page.getByTestId('session.child.link').first(),
  });
});
