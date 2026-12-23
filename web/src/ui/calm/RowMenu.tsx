// The action of a table row (06-web.md section 12.3a, "Tables"): one 16 px three-dot button without a frame, 32 x 32
// from `md` and 44 x 44 below, named "Actions for <name>", that opens the design's menu of the row's actions. A
// destructive action stands last, below a line, in red (`danger`). It is the menu of `ActionGroup` in the look of a row,
// so the keyboard works the same (the arrows, Home, End, Escape back to the button). Put it in the last column of a
// `ResponsiveTable` with `kind: 'menu'`: on a phone it stays on the row's first line, at its top right.
import '../../core/i18n/lazy/calm';
import { useI18n } from '../i18n';
import { type Action, ActionGroup } from './ActionGroup';

export interface RowMenuItem extends Action {
  /** A destructive action (remove, revoke): last, below a line, in red. */
  readonly danger?: boolean;
}

export interface RowMenuProps {
  /** The name of the row's thing, in the button's accessible name ("Actions for <name>"). */
  readonly name: string;
  readonly items: readonly RowMenuItem[];
  /** Prefix of the test ids, as `ActionGroup`'s: `<testId>.more` (the button), `.menu`, `.item`, `.destructive`. */
  readonly testId?: string;
  /** Opt-in: the menu opens above its button where below it would be covered (`ActionGroup`'s `flipUp`). */
  readonly flipUp?: boolean;
}

export function RowMenu({ name, items, testId = 'calm.row-menu', flipUp = false }: RowMenuProps) {
  const { t } = useI18n();
  if (items.length === 0) return null;
  return (
    <ActionGroup
      look="row"
      flipUp={flipUp}
      label={t('calm.row.actions', { name })}
      more={items.filter((item) => item.danger !== true)}
      destructive={items.filter((item) => item.danger === true)}
      testId={testId}
    />
  );
}
