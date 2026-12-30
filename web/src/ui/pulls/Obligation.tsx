// What the merge of a pull-request link left open (ADR-1153, `pr_link_obligation` of the row): "merged, review
// pending" while Review 1 or Review 2 of the merged head is owed, "merged, fix pending" while a Review 2 defect waits
// for its fix pull request. The hub decides the state (E-58); a met obligation, or none, shows nothing. A state word
// with its tone (`calm/StateLabel`, ADR-796), in the one row of the link (`PullRow`) and in the compact line of a
// situation-view entry (`screens/home/PullLine`).
import type { PullLink } from '../../core/pulls/state';
import { StateLabel } from '../calm/StateLabel';
import { useI18n } from '../i18n';

export function MergeObligation({ link, testId }: { readonly link: PullLink; readonly testId: string }) {
  const { t } = useI18n();
  const state = link.obligation?.state;
  if (state !== 'review' && state !== 'fix') return null;
  return (
    <span className="inline-flex min-w-0 max-w-full" data-testid={testId} data-obligation={state}>
      <StateLabel label={t(`pulls.obligation.${state}`)} tone="warn" code={state} testId={`${testId}.label`} wrap />
    </span>
  );
}
