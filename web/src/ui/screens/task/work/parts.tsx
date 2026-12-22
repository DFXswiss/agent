// What the parts of the task page in two columns share (ADR-906 section 10; work package WM-08): the task in words for
// a message (its key or handle before its title, `keyedWords` of the shared part that names a task), what a part says -
// each event of a part is said once, by its own region (the shared `LiveRegion` of `ui/a11y`), never by an alert as
// well -, a refusal in the page's words (shown in DragDrop's `RefusalBox`), and one item of the detail column.
import { type ReactNode, type RefObject, useCallback, useState } from 'react';
import type { TaskRow } from '../../../../core/store/slices/tasks';
import { type Refused } from '../../../../core/work/transitions';
import { useI18n } from '../../../i18n';
import { refusalText } from '../../../work/DragDrop';
import { useTaskLabel } from '../../../work/TaskName';
import { useTitle } from '../../tasks/hooks';
import '../../../../core/i18n/lazy/tasks';
import '../../../../core/i18n/lazy/tickets';
import '../../../../core/i18n/lazy/work';

/** `row` in words: its key (or handle) before its title. */
export function useTaskWords(row: TaskRow): string {
  const { t } = useI18n();
  const title = useTitle(row);
  const label = useTaskLabel(row);
  const text = title.status === 'verified' ? title.text : t('tasks.title.loading');
  return label === null || label.kind === 'none' ? text : `${label.text} ${text}`;
}

/** What a part says: the text of its live region, set anew for every event (a repeated text is said again). */
export function useSaid(): [{ readonly text: string; readonly round: number }, (text: string) => void] {
  const [said, setSaid] = useState({ text: '', round: 0 });
  const say = useCallback((text: string) => setSaid((was) => ({ text, round: was.round + 1 })), []);
  return [said, say];
}

type Translate = (key: string, values?: Record<string, string | number>) => string;

/**
 * A refusal of the hub in words (`core/work/transitions.ts`, `pageRefusal`): a move of the status button in the words of
 * the shared drag and drop (`refusalText`), every other write of the page in the page's own. `own` names the texts a
 * field says for a reason of its own (the type's `invalid`, the parent's `hierarchy`).
 */
export function refusedText(
  t: Translate,
  refused: Refused,
  task: string,
  target: string,
  kind: 'move' | 'field',
  own: Partial<Record<Refused['reason'], string>> = {},
): string {
  const mine = own[refused.reason];
  // `target` is what the write named: the type, the parent
  if (mine !== undefined) return t(mine, { task, target, type: target, parent: target });
  if (refused.reason === 'moving') return t('work.page.refused.moving', { task });
  if (kind === 'move' && refused.reason !== 'invalid' && refused.reason !== 'quota') {
    return refusalText(t, refused.reason, refused.conditions, task, target);
  }
  // a field the hub judged again: transition and condition cannot come of it, they read as a change meanwhile
  const reason = refused.reason === 'transition' || refused.reason === 'condition' ? 'conflict' : refused.reason;
  return t(`work.page.refused.${reason === 'hierarchy' ? 'conflict' : reason}`, { task });
}

/** One item of the detail column: its label and its value. */
export function DetailItem({
  label,
  testId,
  children,
  wide = false,
  focusRef,
}: {
  readonly label: ReactNode;
  readonly testId: string;
  readonly children: ReactNode;
  /** The item takes the whole row of the facts grid (the watchers and the time of WM-17, which hold a list and forms). */
  readonly wide?: boolean;
  /** The item itself takes the focus where the control that had it goes (a "Read again" that is the item's only
   *  control), focusable by the focus rule alone - as the children's section of WM-08 (`TaskChildren.tsx`). */
  readonly focusRef?: RefObject<HTMLDivElement>;
}) {
  return (
    <div
      ref={focusRef}
      {...(focusRef !== undefined && { tabIndex: -1 })}
      className={`flex min-w-0 flex-col gap-2${wide ? ' col-span-full' : ''}${focusRef === undefined ? '' : ' focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus'}`}
      data-testid={testId}
    >
      <dt className="text-xs text-theme-text-subtle">{label}</dt>
      <dd className="flex min-w-0 flex-wrap items-center gap-2 break-words text-sm text-theme-text">{children}</dd>
    </div>
  );
}

/** Gives `node` the focus where it is mounted and the focus is nowhere else of use (on the body or inside `root`). */
export function focusBack(node: HTMLElement | null, root: HTMLElement | null = null): void {
  const active = document.activeElement;
  const lost = active === document.body || (root !== null && root.contains(active));
  if (node !== null && lost) node.focus();
}
