// What the member page says once an existing account was added (ADR-060, ADR-073): the person is a member now, and every
// member sees the name - said only when it was saved. A name that could not be saved, and an invitation of the person
// that could not be closed, are named with their reason and can be tried again (ADR-4749).
import '../../../core/i18n/lazy/members';
import { formatAccountCode } from '../../../core/crypto/identity';
import { closeSettledInvites, giveName } from '../../../core/org/names';
import { FailedStep, useFailedStep } from '../../followups/FailedStep';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import type { Admitted } from './AdmitSection';

export function AdmitDone({ org, admitted }: { readonly org: string; readonly admitted: Admitted }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { identity, name } = admitted;
  const naming = useFailedStep(admitted.unnamed, () => giveName(app.tasks, org, identity.userId, name));
  const settling = useFailedStep(admitted.unsettled, () => closeSettledInvites(app.tasks, org, identity.userId));
  const values = { name, code: formatAccountCode(identity.accountCode) };
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <p role="status" className="text-sm" data-testid="members.admit.done">
        {naming.code === null ? t('members.admit.done', values) : t('members.admit.done-unnamed', values)}
      </p>
      {naming.code !== null && (
        <FailedStep
          kind="admit-name"
          about={name}
          code={naming.code}
          again={naming.again}
          testId="members.admit.unnamed"
        />
      )}
      {settling.code !== null && (
        <FailedStep kind="admit-invites" code={settling.code} again={settling.again} testId="members.admit.unsettled" />
      )}
    </div>
  );
}
