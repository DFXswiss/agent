// The access a new member gets to each further workgroup (the invitation by link and "Add existing account"): one
// select of the access per workgroup in the shared `Picker`, so an organization with many workgroups is searched and
// the chosen ones stay named with their access.
import type { Access } from '../../../core/org/members';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import { Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { FIELD, LABEL } from './ActionDialog';
import '../../../core/i18n/lazy/lists';
import '../../../core/i18n/lazy/members';

interface Item {
  readonly wg: string;
  readonly name: string;
  readonly access: Access | undefined;
  /** The name with the access in words; null without an access. */
  readonly chosen: string | null;
  readonly testId: string;
  readonly choose: (value: string) => void;
}

const itemKey = (item: Item): string => item.wg;
const itemText = (item: Item): string => item.name;
const itemChosen = (item: Item): string | null => item.chosen;

function AccessRow({ item }: RowProps<Item>) {
  const { t } = useI18n();
  return (
    <label className={LABEL}>
      {item.name}
      <select
        className={FIELD}
        value={item.access ?? ''}
        onChange={(event) => item.choose(event.target.value)}
        data-testid={`${item.testId}.${item.wg}`}
      >
        <option value="">{t('members.access.none')}</option>
        <option value="read">{t('members.access.read')}</option>
        <option value="write">{t('members.access.write')}</option>
      </select>
    </label>
  );
}

export function AccessPicker({
  wgs,
  directory,
  value,
  onChange,
  testId,
}: {
  readonly wgs: readonly string[];
  readonly directory: Directory;
  readonly value: Readonly<Record<string, Access>>;
  readonly onChange: (value: Record<string, Access>) => void;
  /** The test id of the picker; the select of a workgroup is `<testId>.<wg>`. */
  readonly testId: string;
}) {
  const { t } = useI18n();
  const items = wgs.map((wg): Item => {
    const name = directory.workgroups.get(wg) ?? t('members.wg.unnamed');
    const access = value[wg];
    return {
      wg,
      name,
      access,
      chosen: access === undefined ? null : `${name} (${t(`members.access.${access}`)})`,
      testId,
      choose: (next) => {
        const chosen = { ...value };
        if (next === '') delete chosen[wg];
        else chosen[wg] = next as Access;
        onChange(chosen);
      },
    };
  });
  if (items.length === 0) return null;
  return (
    <Picker
      items={items}
      getKey={itemKey}
      text={itemText}
      Row={AccessRow}
      testId={testId}
      label={t('lists.picker.workgroups')}
      chosen={itemChosen}
    />
  );
}
