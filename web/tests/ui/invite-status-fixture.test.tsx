// U-WEB-ui-members (KOR-36, ADR-073; 03-api.md §4.2): the inviter's list shows the hub's status of each invitation and
// computes none of its own. The shared fixture contracts/fixtures/api/org-invites-list.response/valid/statuses.json is
// the hub answer the hub test checks against its `status_of` and the agent tool test prints
// (tests/platform/tool/test_invite_status.py): the browser shows the same statuses for it as the tool.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { render, screen, waitFor, within } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { Invite, OrgState, Principal } from '../../src/core/log/state';
import type { InviteRow } from '../../src/core/org/invites';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { I18nProvider } from '../../src/ui/i18n';
import { InviteStatuses } from '../../src/ui/screens/members/InviteSection';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { FakeClient } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const ORG_ID = 'org-1';
const FIXTURE = join(
  import.meta.dirname,
  '../../../contracts/fixtures/api/org-invites-list.response/valid/statuses.json',
);
const ANSWER = JSON.parse(readFileSync(FIXTURE, 'utf8')) as { invites: InviteRow[] };
/** What the agent tool prints for the fixture (test_invite_status.py `SHOWN`), newest first. */
const SHOWN = [
  ['AQEBAQEBAQEBAQEBAQEBAQ', 'open'],
  ['AgICAgICAgICAgICAgICAg', 'opened'],
  ['AwMDAwMDAwMDAwMDAwMDAw', 'registered'],
  ['BAQEBAQEBAQEBAQEBAQEBA', 'settled'],
  ['BQUFBQUFBQUFBQUFBQUFBQ', 'accepted'],
];
const SETTLED_BY = '0193000b-0000-7000-8000-00000000000b';
const ACCEPTED_BY = '0193000c-0000-7000-8000-00000000000c';

/**
 * The verified log that goes with the hub's rows (as the tool test builds it): every invitation at its `log_seq`, an
 * accept (seq 100 + log_seq) that admitted `used_by`, an `invite_revoke` (seq 200 + log_seq), the settled account as
 * an active user member.
 */
function logOf(rows: readonly (InviteRow & Record<string, unknown>)[]): OrgState {
  const invites = new Map<string, Invite>();
  const principals = new Map<string, Principal>();
  for (const row of rows) {
    const seq = row.log_seq as number;
    const used = row.used_by as string | null;
    invites.set(row.invite_id, {
      inviteId: row.invite_id,
      pkInv: 'pk',
      kind: row.kind,
      role: 'member',
      wgs: {},
      expires: row.expires_at,
      seq,
      revokedSeq: row.revoked_at === null ? null : 200 + seq,
      acceptedSeq: used === null ? null : 100 + seq,
      createdBy: 'alice',
      creatorEnded: false,
    });
    if (used !== null) principals.set(used, { id: used, joinedSeq: 100 + seq } as Principal);
    if (row.status === 'settled')
      principals.set(row.accepted_by!, {
        id: row.accepted_by!,
        kind: 'user',
        joinedSeq: 300,
        removedSeq: null,
      } as Principal);
  }
  const member = (id: string) => principals.get(id) ?? null;
  return { invites, principals, member } as unknown as OrgState;
}

describe('the shared invitation-status fixture in the browser', () => {
  // jsdom has no layout
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('shows the hub’s status of each invitation, the same the agent tool prints', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG_ID}/invites`, () => ANSWER);
    const app = { store: {}, tasks: { client, now: () => Date.parse('2026-11-22T12:00:00.000Z') }, config: {} };
    render(
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <InviteStatuses
            org={ORG_ID}
            version={0}
            allTo="/all"
            state={logOf(ANSWER.invites as never)}
            directory={{
              ...EMPTY_DIRECTORY,
              orgName: 'Org',
              members: new Map([
                [SETTLED_BY, 'Sam'],
                [ACCEPTED_BY, 'Cleo'],
              ]),
              sources: new Map([
                [SETTLED_BY, { source: 'own', by: null }],
                [ACCEPTED_BY, { source: 'own', by: null }],
              ]),
            }}
          />
        </I18nProvider>
      </AppEnvProvider>,
    );
    const items = () => [
      ...(screen.queryByTestId('members.invites.rows')?.querySelectorAll<HTMLElement>('tbody > tr[data-status]') ?? []),
    ];
    await waitFor(() => expect(items()).toHaveLength(SHOWN.length));
    const rows = items();
    expect(rows.map((row) => row.dataset.status)).toEqual(SHOWN.map(([, status]) => status));
    const text = (row: HTMLElement) => within(row).getByTestId('members.invites.status').textContent;
    // the member the hub names as having joined (`accepted_by`) is shown by name
    expect(text(rows[3]!)).toContain('Sam');
    // an accepted one as the prototype words it: the member in the title, the status one word
    expect(text(rows[4]!)).toBe('Accepted');
    expect(within(rows[4]!).getByTestId('members.invites.for')).toHaveTextContent('Invitation for Cleo');
  });
});
