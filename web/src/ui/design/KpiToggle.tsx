export interface KpiItem<K extends string> {
  readonly key: K;
  readonly label: string;
  readonly count: number | string;
  readonly testId: string;
  /** Second line under the label. Omitted when the toggle has none. */
  readonly hint?: string;
  /** Raw `data-count` on the button. Omitted when the caller does not expose one. */
  readonly dataCount?: string;
  /** Test id of the number. Omitted when the number is not addressed on its own. */
  readonly valueTestId?: string;
}

export interface KpiToggleProps<K extends string> {
  readonly items: readonly KpiItem<K>[];
  readonly active: K | null;
  readonly onChange: (next: K | null) => void;
  readonly label: string;
  /** Defaults to `design.kpi-toggle` so existing callers keep that id. */
  readonly testId?: string;
  /** The task dashboard keeps its compact inline presentation. */
  readonly variant?: 'kpi' | 'counter';
}

const COUNTER_BUTTON =
  'flex min-h-11 min-w-11 items-center gap-2 rounded border px-3 text-sm aria-pressed:border-blue-700 ' +
  'aria-pressed:bg-blue-50 aria-pressed:font-semibold border-gray-300';

/** A row of filter counters; clicking the selected counter clears the filter. */
export function KpiToggle<K extends string>({
  items,
  active,
  onChange,
  label,
  testId = 'design.kpi-toggle',
  variant = 'kpi',
}: KpiToggleProps<K>) {
  return (
    <div
      role="group"
      aria-label={label}
      className={variant === 'counter' ? 'flex flex-wrap gap-2' : 'dw-kpis'}
      data-testid={testId}
    >
      {items.map((item) => {
        const on = item.key === active;
        return (
          <button
            key={item.key}
            type="button"
            className={variant === 'counter' ? COUNTER_BUTTON : `dw-card dw-kpi${on ? ' dw-on' : ''}`}
            aria-pressed={on}
            onClick={() => onChange(on ? null : item.key)}
            data-testid={item.testId}
            {...(item.dataCount === undefined ? {} : { 'data-count': item.dataCount })}
          >
            {variant === 'counter' ? (
              <>
                <span>{item.label}</span>
                <span
                  className="font-semibold tabular-nums"
                  {...(item.valueTestId === undefined ? {} : { 'data-testid': item.valueTestId })}
                >
                  {item.count}
                </span>
              </>
            ) : (
              <>
                <b {...(item.valueTestId === undefined ? {} : { 'data-testid': item.valueTestId })}>{item.count}</b>
                <span>{item.label}</span>
                {item.hint !== undefined && <span>{item.hint}</span>}
              </>
            )}
          </button>
        );
      })}
    </div>
  );
}
