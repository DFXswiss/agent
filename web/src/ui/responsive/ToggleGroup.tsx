// The one switch between a few views of a screen (a closed list of values): a named group of buttons, the chosen one
// pressed (`aria-pressed`), each at least 44 px high. The start page's "By situation | By person" and the task
// dashboard's "List | Table | Board" are this switch; the task board's column chooser on phones is this switch too
// (`fill`). A value written to the hub at once uses it as well (the colour of an epic on the task page, WM-08): each
// value with its swatch (`icon`), in a grid of two columns (`grid`), and while the write waits for the hub the buttons
// stay focusable and ignore activation (`busy`: a disabled control would drop the focus).
import type { ReactNode } from 'react';

export function ToggleGroup<T extends string>({
  value,
  values,
  label,
  text,
  onChange,
  testId,
  data,
  fill = false,
  icon,
  busy = false,
  grid = false,
}: {
  readonly value: T;
  readonly values: readonly T[];
  /** The group's accessible name. */
  readonly label: string;
  readonly text: (value: T) => string;
  readonly onChange: (value: T) => void;
  /** The group's test id; each button is `<testId>.<value>`. */
  readonly testId: string;
  /** Further `data-*` attributes of the group. */
  readonly data?: Readonly<Record<`data-${string}`, string>>;
  /** Equal-width compact buttons that fill the row (the board's column chooser on phones). */
  readonly fill?: boolean;
  /** What a button shows before its text (a colour's swatch). */
  readonly icon?: (value: T) => ReactNode;
  /** A choice waits for the hub: the group is busy and its buttons ignore activation, focusable as before. */
  readonly busy?: boolean;
  /** The values in a grid of two columns, each a row of its own look (the colours of an epic). */
  readonly grid?: boolean;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      aria-busy={busy || undefined}
      className={
        grid
          ? 'grid w-full grid-cols-2 gap-1'
          : fill
            ? 'grid w-full auto-cols-fr grid-flow-col rounded border border-gray-300'
            : 'flex self-start rounded border border-gray-300'
      }
      data-testid={testId}
      {...data}
    >
      {values.map((item) => (
        <button
          key={item}
          type="button"
          className={
            grid
              ? 'flex min-h-11 min-w-0 items-center gap-2 rounded px-2 text-left text-sm text-theme-text hover:bg-theme-surface-sunken focus-visible:outline focus-visible:outline-2 focus-visible:outline-theme-focus aria-pressed:bg-theme-accent-surface aria-pressed:font-semibold'
              : `${fill ? 'min-h-11 min-w-0 px-1 text-xs' : 'min-h-11 px-4 text-sm'} first:rounded-l last:rounded-r ${
                  value === item ? 'bg-blue-700 text-white' : 'bg-white text-gray-800'
                }`
          }
          aria-pressed={value === item}
          aria-disabled={busy || undefined}
          onClick={() => {
            if (!busy) onChange(item);
          }}
          data-testid={`${testId}.${item}`}
        >
          {icon?.(item)}
          {text(item)}
        </button>
      ))}
    </div>
  );
}
