// Members and rights (06-web.md section 7.1, route `/o/:org/members`, right org:member, edit: admin), in the DFX Work
// design: the page head with "Leave organization", the admin's "+" in the head of the members' card (the one dialog
// that invites by link or adds an existing account, `AddMember`), the first ten members as the design's card table
// with sortable heads (`MemberTable.tsx`) and the link to every one (`AllMembersScreen.tsx`), and for an admin the
// ten newest invitations with the link to theirs (`InviteSection.tsx`). The list comes from the verified log (names:
// the member's own `member.profile`, else a provisional name an admin gave – who gave it is the name's tooltip –,
// else "Name not known yet"; the ID only on request, ADR-073: "Copy ID" of the row menu). The role is a plain word;
// the workgroups and their access a quiet line ("reads as admin" for an access an admin has only by its role,
// ADR-058). The prototype's columns "Open tasks", "Waiting" and "Running agents" are the hub's counts by responsible
// person as it sends them (`usePeopleCounts`, only while the hub has `work_management` on): `open`,
// `by_work_state.waiting` and `active`, nothing added up; "Waiting" only from a hub that counts the task states per
// person (DFX-WORK-STATES, the answer's form), in the reader's locale; a member the answer does not name has 0, or
// "–" when the hub cut its list of people (`complete` false, said above the card). Every change - enter or change a
// provisional name, change the role (not for the last admin), grant workgroup access (optionally with history),
// remove an explicit access, remove the member - is an item of the row menu and runs through the confirmation dialog
// ("Saving …", `submitBatch`, `member-org.tsx`). Every member can leave (not the last admin). Controls the user's
// verified rights do not allow are not rendered (section 1.2). An admin also sees the accounts and access of the
// members (ADR-1811, `AccessParts.tsx`): the summary "Konten und Zugänge" above the member card, the hub's figures of
// each person's permanent access and sessions as one column of the same table and each person's details in a
// read-only dialog from its row menu's "Show access"; a member who is no admin sees none of it and the page asks the
// hub for none of it.
import '../../../core/i18n/lazy/members';
import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatAccountCode } from '../../../core/crypto/identity';
import { Page, PageHead } from '../../calm/Page';
import { useI18n } from '../../i18n';
import { PeopleStatus } from '../tasks/Grouping';
import { AccessSummary } from './AccessParts';
import { BUTTON, ICON_BUTTON, PlusIcon } from './ActionDialog';
import { AddMember } from './AddMember';
import type { Admitted } from './AdmitSection';
import { InviteStatuses } from './InviteSection';
import { MemberDialogs, MembersClosed, useMemberOrg } from './member-org';
import { MemberList } from './MemberTable';
import { allMembersPath, memberInvitesPath } from './paths';
import { useMemberTotal } from './useMemberTotal';

export function MembersScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const view = useMemberOrg(org);
  const { state, directory, admin, rows, open, setOpen } = view;
  const [version, setVersion] = useState(0);
  const [admitted, setAdmitted] = useState<Admitted | null>(null);
  const total = useMemberTotal(org, rows.length);
  if (state === null || !view.member) return <MembersClosed view={view} />;
  const me = rows.find((row) => row.isMe)!;
  const close = () => setOpen(null);
  // the prototype's page: "Leave organization" in the page head, the admin's "+" in the head of the members' card
  const tools = !me.lastAdmin ? (
    <button type="button" className={BUTTON} onClick={() => setOpen({ kind: 'leave' })} data-testid="members.leave">
      {t('members.leave.open')}
    </button>
  ) : undefined;
  const cardTools = (
    <>
      {admin && (
        <button
          type="button"
          className={ICON_BUTTON}
          aria-label={t('members.invite.open')}
          aria-haspopup="dialog"
          title={t('members.invite.open')}
          onClick={() => {
            setAdmitted(null);
            setOpen({ kind: 'add' });
          }}
          data-testid="members.invite.open"
        >
          <PlusIcon />
        </button>
      )}
    </>
  );
  return (
    <Page
      head={<PageHead title={t('members.title')} {...(tools !== undefined && { tools })} />}
      testId="members.screen"
    >
      {admitted !== null && (
        <p role="status" className="text-sm" data-testid="members.admit.done">
          {t('members.admit.done', { name: admitted.name, code: formatAccountCode(admitted.identity.accountCode) })}
          {!admitted.named && ` ${t('members.admit.unnamed')}`}
        </p>
      )}
      {admin && <AccessSummary org={org} read={view.access} now={view.now} />}
      {view.counting && <PeopleStatus people={null} failed={false} counting />}
      <MemberList
        {...view.columns}
        rows={rows}
        tools={cardTools}
        allTo={allMembersPath(org)}
        total={total}
        onShown={view.setShown}
      />
      {admin && (
        <InviteStatuses
          org={org}
          state={state}
          version={version}
          directory={directory}
          allTo={memberInvitesPath(org)}
        />
      )}
      {open?.kind === 'add' && (
        <AddMember
          org={org}
          state={state}
          directory={directory}
          onInvited={() => setVersion((v) => v + 1)}
          onAdmitted={(result) => {
            setAdmitted(result);
            close();
          }}
          onClose={close}
        />
      )}
      <MemberDialogs view={view} />
    </Page>
  );
}
