// A destructive action of the merge views (revoke a grant, cancel a request) with its confirmation (calm pages C13,
// 06-web.md section 12.3c): the action stands in the destructive group of the shared `ActionGroup`, never beside a
// harmless one, and its menu is named with the thing it acts on, since a page holds several. Selecting it opens the
// shared confirmation dialog of destructive changes (`ActionDialog`, danger) that says exactly what is revoked or
// cancelled; only its confirm button acts.
//
// In the DFX Work design the action of a table row or of a card's row is the row's menu (`RowMenu`, 06-web.md section
// 12.3a): with `row` the menu is that three-dot button, named "Actions for <row>", and the action stands in it in red.
import { useState } from 'react';
import { ActionGroup } from '../calm/ActionGroup';
import { RowMenu } from '../calm/RowMenu';
import { useI18n } from '../i18n';
import { ActionDialog } from '../screens/members/ActionDialog';
import '../../core/i18n/lazy/merge';

export function ConfirmDanger({
  label,
  name,
  row = false,
  question,
  busy,
  onConfirm,
  testId,
}: {
  /** The action's words. */
  readonly label: string;
  /** The name of the thing it acts on (several on one page), and how its menu looks: `row` the row's menu
   *  (`RowMenu`, named "Actions for <name>"), else the shared menu named `<label>: <name>`. */
  readonly name: string;
  readonly row?: boolean;
  /** What exactly happens, in words: the person, repository and base, or the pull request. */
  readonly question: string;
  readonly busy: boolean;
  readonly onConfirm: () => void;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const [asking, setAsking] = useState(false);
  const action = { id: testId, label, onSelect: () => setAsking(true), disabled: busy, testId };
  return (
    <>
      {row ? (
        <RowMenu name={name} items={[{ ...action, danger: true }]} testId={`${testId}.actions`} />
      ) : (
        <ActionGroup label={`${label}: ${name}`} destructive={[action]} testId={`${testId}.actions`} />
      )}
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
