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
  'route:/o/:org/t/:task/sessions/:session/record',
  'list:browser.record',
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

// the full action record of a session's browser, behind "Show all" of the tab "Browser"
test('route:/o/:org/t/:task/sessions/:session/record', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/sessions/:session/record',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/sessions/${volume.data.big_session}/record`),
    ready: (page) => page.getByTestId('browser.record.row').first(),
    primary: (page) => page.getByTestId('browser.record.page.back'),
    also: ['list:browser.record'],
  });
});
