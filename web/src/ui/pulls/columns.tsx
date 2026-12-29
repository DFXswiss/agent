// The one row design of every list of pull requests (ADR-1516 section 12): the same columns in the same order, whether a
// list shows the open pull requests of the setting's repositories (`OpenRow`) or the ones linked to tasks (`PullRow`).
// From `md` a row is one grid line: the pull request with its title, author, task and responsible person; its state and
// what holds it; what happens next; when it was opened; and, where a row has actions, its menu. On a phone the parts
// stand one below the other. A long text wraps inside its own cell, never into the next one.
import { useI18n } from '../i18n';

const GRID = 'md:grid md:items-start md:gap-x-4';
/** The columns of a list whose rows have no actions. */
export const PULL_GRID = `${GRID} md:grid-cols-[minmax(0,2.4fr)_minmax(0,1.6fr)_minmax(0,1.3fr)_minmax(0,0.9fr)]`;
/** The same columns and the menu of the row. */
export const PULL_GRID_MENU = `${GRID} md:grid-cols-[minmax(0,2.4fr)_minmax(0,1.6fr)_minmax(0,1.3fr)_minmax(0,0.9fr)_2.75rem]`;

/** The head of the columns from `md`; `menu` for the rows with a menu. */
export function PullColumns({ menu = false, testId }: { readonly menu?: boolean; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <div
      className={`hidden min-w-0 border-b border-gray-200 px-4 py-2 text-xs font-medium text-gray-600 ${menu ? PULL_GRID_MENU : PULL_GRID}`}
      aria-hidden="true"
      data-testid={testId}
    >
      <span>{t('pulls.col.pull')}</span>
      <span>{t('pulls.col.state')}</span>
      <span>{t('pulls.col.next')}</span>
      <span>{t('pulls.col.times')}</span>
      {menu && <span className="sr-only">{t('pulls.col.actions')}</span>}
    </div>
  );
}
