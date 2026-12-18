// A destructive action of the merge views (revoke a grant, cancel a request) with its confirmation (calm pages C13,
// 06-web.md section 12.3c): the action stands in the destructive group of the shared `ActionGroup`, never beside a
// harmless one, and its menu is named with the thing it acts on, since a page holds several. Selecting it opens the
// shared confirmation dialog of destructive changes (`ActionDialog`, danger) that says exactly what is revoked or
// cancelled; only its confirm button acts.
import { useState } from 'react';
import { ActionGroup } from '../calm/ActionGroup';
import { useI18n } from '../i18n';
import { ActionDialog } from '../screens/members/ActionDialog';
import '../../core/i18n/lazy/merge';

export function ConfirmDanger({
  label,
  menuLabel,
  question,
  busy,
  onConfirm,
  testId,
}: {
  /** The action's words. */
  readonly label: string;
  /** The accessible name of its menu: the action with the thing it acts on (several on one page). */
  readonly menuLabel: string;
  /** What exactly happens, in words: the person, repository and base, or the pull request. */
  readonly question: string;
  readonly busy: boolean;
  readonly onConfirm: () => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const [asking, setAsking] = useState(false);
  return (
    <>
      <ActionGroup
        label={menuLabel}
        destructive={[{ id: testId, label, onSelect: () => setAsking(true), disabled: busy, testId }]}
        testId={`${testId}.actions`}
      />
      {asking && (
        <ActionDialog
          title={label}
          testId={`${testId}.confirm`}
          confirmLabel={t('merge.confirm.yes')}
          danger
          run={() => Promise.resolve(onConfirm())}
          onDone={() => setAsking(false)}
          onClose={() => setAsking(false)}
        >
          <p className="text-sm" data-testid={`${testId}.question`}>
            {question}
          </p>
        </ActionDialog>
      )}
    </>
  );
}
