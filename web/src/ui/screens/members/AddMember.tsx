// The one dialog that adds a member (06-web.md section 7.1, the design's "Invite user"): the "+" of the member page
// opens it, and its segmented control switches between "Invite by link" (`InviteForm`, ADR-005) and "Add existing
// account" (`AdmitForm`, ADR-060). A created invitation replaces the form by its link and code, shown once, with the
// dialog's one button "Done"; an admitted account closes the dialog and the page says who is a member now.
import '../../../core/i18n/lazy/members';
import { useState } from 'react';
import type { CreatedInvite } from '../../../core/org/invites';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { Segmented } from '../../calm/Segmented';
import { useI18n } from '../../i18n';
import { Dialog } from './Dialog';
import { type Admitted, AdmitForm } from './AdmitSection';
import { InviteForm, InviteResult } from './InviteSection';

/** The two ways of adding a member. */
export type AddMode = 'invite' | 'admit';
const MODES: readonly AddMode[] = ['invite', 'admit'];

export function AddMember(props: {
  readonly org: string;
  readonly state: OrgState;
  readonly directory: Directory;
  readonly onInvited: () => void;
  readonly onAdmitted: (admitted: Admitted) => void;
  readonly onClose: () => void;
}) {
  const { org, state, directory, onInvited, onAdmitted, onClose } = props;
  const { t } = useI18n();
  const [mode, setMode] = useState<AddMode>('invite');
  const [created, setCreated] = useState<CreatedInvite | null>(null);
  if (created !== null) {
    return (
      <Dialog
        title={t('members.invite.result.title')}
        testId="members.add"
        onClose={onClose}
        dismiss={t('members.invite.done')}
        dismissTestId="members.invite.done"
      >
        <InviteResult created={created} />
      </Dialog>
    );
  }
  return (
    <Dialog title={t('members.invite.open')} testId="members.add" onClose={onClose}>
      <Segmented
        value={mode}
        values={MODES}
        label={t('members.add.mode')}
        text={(value) => t(`members.add.mode.${value}`)}
        onChange={setMode}
        testId="members.add.mode"
      />
      {mode === 'invite' ? (
        <InviteForm
          org={org}
          state={state}
          directory={directory}
          onCreated={(result) => {
            setCreated(result);
            onInvited();
          }}
          onCancel={onClose}
        />
      ) : (
        <AdmitForm org={org} state={state} directory={directory} onDone={onAdmitted} onCancel={onClose} />
      )}
    </Dialog>
  );
}
