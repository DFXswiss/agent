// Rule E-58 for the heads of cards: a card whose list the hub cuts, pages or truncates, or whose rows the browser
// narrows by a state or a search, names no number beside its title - the length of the loaded rows is no figure of the
// database. This source test finds the opening tag of each such card (`<Card` or `<ResponsiveTable`) by a marker of it
// and fails when the tag passes `count` again; the cards of complete lists (the members and workgroups of the verified
// log, a task's labels) and the hub's own figures keep theirs.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { WEB_DIR } from '../helpers';

/** The cards without a number: the file, a marker inside the card's opening tag, and why the list is not complete. */
const UNCOUNTED: readonly (readonly [file: string, marker: string, why: string])[] = [
  ['src/ui/task-tabs/audit/AuditTab.tsx', 'testId="audit.log"', 'the newest audit rows only'],
  ['src/ui/screens/members/InviteSection.tsx', 'testId="members.invites"', 'the invitations are read in pages'],
  ['src/ui/screens/members/OpenInvites.tsx', 'testId={PREFIX}', 'the invitations are read in pages'],
  ['src/ui/screens/platform-invites/PlatformInvitesScreen.tsx', 'testId="platform-invites.list"', 'read in pages'],
  [
    'src/ui/screens/platform-operations/PlatformOperationsScreen.tsx',
    'testId="platform-operations.list"',
    'the first ten items only, the link names the number of the hub',
  ],
  ['src/ui/settings/sections/billing/index.tsx', 'testId="billing.history"', 'the newest credits only'],
  ['src/ui/task-tabs/history/HistoryTab.tsx', "title={t('ticketing.history.heading')}", 'its link names it'],
  ['src/ui/task-tabs/operations/OperationsTab.tsx', 'testId="operations"', 'the operations are read in pages'],
  ['src/ui/screens/devices/DeviceTable.tsx', 'testId="devices.card"', 'the devices are read in pages'],
  ['src/ui/screens/devices/DevicesScreen.tsx', "title={t('devices.retired.title')}", 'of the loaded device pages'],
  ['src/ui/screens/repos/ReposScreen.tsx', 'testId="repos.list"', 'narrowed by the tile'],
  [
    'src/ui/screens/open-pulls/OpenPullsScreen.tsx',
    'testId="open-pulls.repos"',
    'the first ten rows only, the figures are the summary',
  ],
  ['src/ui/screens/session/SessionGraph.tsx', 'testId="session.graph"', 'the link names the number of the hub'],
  ['src/ui/task-tabs/sessions/SessionsTab.tsx', 'testId="sessions"', 'the link names the number of the hub'],
  [
    'src/ui/task-tabs/consumption/ConsumptionTab.tsx',
    "title={t('consumption.machines-breakdown')}",
    'the test runs are sealed',
  ],
  [
    'src/ui/task-tabs/participants/PeopleTab.tsx',
    "title={t('task.tab.people')}",
    'the link names the number of the hub',
  ],
  ['src/ui/screens/milestones/MilestonesScreen.tsx', 'testId="milestones.open"', 'narrowed by the tile and search'],
];

/** The opening tag of the card around `marker`: from the nearest `<Card` or `<ResponsiveTable` before it to the
 *  first `>` outside braces (an arrow `=>` inside an expression stays inside the braces). */
export function openingTag(source: string, marker: string): string {
  const at = source.indexOf(marker);
  if (at < 0) throw new Error(`marker not found: ${marker}`);
  const start = Math.max(source.lastIndexOf('<Card', at), source.lastIndexOf('<ResponsiveTable', at));
  if (start < 0) throw new Error(`no card before ${marker}`);
  let depth = 0;
  for (let index = start; index < source.length; index += 1) {
    const char = source[index];
    if (char === '{') depth += 1;
    else if (char === '}') depth -= 1;
    else if (char === '>' && depth === 0) return source.slice(start, index + 1);
  }
  throw new Error(`unclosed tag at ${marker}`);
}

describe('card heads name no count of a list that is not complete (rule E-58)', () => {
  it('finds the opening tag and its count', () => {
    const tag = openingTag(
      '<Card title={x} count={rows.length} tools={() => <b />} testId="a">body</Card>',
      'testId="a"',
    );
    expect(tag).toMatch(/count=\{rows\.length\}/);
    expect(tag.endsWith('testId="a">')).toBe(true);
  });

  it.each(UNCOUNTED)('%s: the card at %s passes no count (%s)', (file, marker) => {
    const tag = openingTag(readFileSync(join(WEB_DIR, file), 'utf8'), marker);
    expect(tag).not.toMatch(/(^|\s)count=/);
  });
});
