// What holds a pull request whose reviews, checks and merge state are clean, in one line: that it is not ready to merge,
// the condition of the hub's merge and what the hub found (`merge_hold` of its answer), in the words of the tree of the
// merge conditions (`ConditionTree.tsx`), so a list and the page of the pull request say the same. Nothing is judged here.
import type { MergeHold } from '../../core/merges/tree';
import { useI18n } from '../i18n';
import '../../core/i18n/lazy/merge';

/** The line of `hold` as text. */
export function useHoldText(): (hold: MergeHold) => string {
  const { t } = useI18n();
  return ({ kind, found }) =>
    t('merge.hold', {
      condition: t(`merge.tree.kind.${kind}`, found.values),
      found: t(`merge.tree.found.${found.code}`, found.values),
    });
}

export function MergeHoldLine({ hold, testId }: { readonly hold: MergeHold | null; readonly testId: string }) {
  const text = useHoldText();
  if (hold === null) return null;
  return (
    <span
      className="min-w-0 text-xs text-gray-700 [overflow-wrap:anywhere]"
      data-testid={testId}
      data-condition={hold.kind}
      data-code={hold.found.code}
    >
      {text(hold)}
    </span>
  );
}
