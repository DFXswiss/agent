// The release of a mailbox to workgroups (KOR-74, ADR-099 section 3; rule E-31) with the shared release control
// (`release/ReleaseChoice.tsx`): saved sealed in the record and as the hub's mirror (`releaseMailbox`); nothing
// checked = released nowhere.
import { releaseMailbox, type Mailbox } from '../../../../core/credentials/mailboxes';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { ReleaseChoice, useReleasable, WorkgroupLabel } from '../release/ReleaseChoice';

export { useReleasable };

/** A workgroup with its organization by their names, in the mailbox texts. */
export function WorkgroupName({ org, wg }: { readonly org: string | undefined; readonly wg: string }) {
  const { t } = useI18n();
  return (
    <WorkgroupLabel org={org} wg={wg} format={(workgroup, name) => t('mailbox.workgroup', { workgroup, org: name })} />
  );
}

export function Release({ item, onSaved }: { readonly item: Mailbox; readonly onSaved: () => void }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  return (
    <ReleaseChoice
      wgs={item.wgs}
      save={(chosen) => releaseMailbox(app.tasks, item.id, chosen)}
      onSaved={onSaved}
      testId="mbrelease"
      texts={{
        label: t('mailbox.release.label'),
        none: t('mailbox.release.none'),
        save: t('mailbox.release.save'),
        saved: t('mailbox.saved'),
        failed: (reason) => t('mailbox.save-failed', { reason }),
        workgroup: (workgroup, org) => t('mailbox.workgroup', { workgroup, org }),
      }}
    />
  );
}
