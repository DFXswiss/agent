// Check boxes of names in the shared `Picker`: several can be chosen, beyond `PICKER_LIMIT` they are searched, and the
// line of the chosen ones names each of them. The caller holds the choice and puts the legend around it.
import { Picker } from './Picker';
import type { RowProps } from './WindowedList';

/** One name to tick. */
export interface CheckOption {
  readonly id: string;
  readonly name: string;
}

interface Item extends CheckOption {
  readonly checked: boolean;
  readonly toggle: () => void;
  readonly attributes: Readonly<Record<string, string>>;
}

const itemKey = (item: Item): string => item.id;
const itemText = (item: Item): string => item.name;
const itemChosen = (item: Item): string | null => (item.checked ? item.name : null);

function CheckRow({ item }: RowProps<Item>) {
  return (
    <label className="flex min-h-11 items-center gap-2">
      <input type="checkbox" checked={item.checked} onChange={item.toggle} {...item.attributes} />
      <span className="min-w-0 [overflow-wrap:anywhere]">{item.name}</span>
    </label>
  );
}

export function CheckPicker({
  options,
  chosen,
  onToggle,
  attributes,
  testId,
  label,
}: {
  readonly options: readonly CheckOption[];
  /** The IDs that are ticked. */
  readonly chosen: readonly string[];
  readonly onToggle: (id: string) => void;
  /** The attributes of one check box (its test id). */
  readonly attributes: (id: string) => Readonly<Record<string, string>>;
  readonly testId: string;
  /** Accessible name of the search field. */
  readonly label: string;
}) {
  const ticked = new Set(chosen);
  const items = options.map(
    (option): Item => ({
      ...option,
      checked: ticked.has(option.id),
      toggle: () => onToggle(option.id),
      attributes: attributes(option.id),
    }),
  );
  // nothing to choose from is the caller's to say, in its own words
  if (items.length === 0) return null;
  return (
    <Picker
      items={items}
      getKey={itemKey}
      text={itemText}
      Row={CheckRow}
      testId={testId}
      label={label}
      chosen={itemChosen}
    />
  );
}
