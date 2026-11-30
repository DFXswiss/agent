export interface KpiItem<K extends string> {
  readonly key: K;
  readonly label: string;
  readonly count: number | string;
  readonly testId: string;
}

export interface KpiToggleProps<K extends string> {
  readonly items: readonly KpiItem<K>[];
  readonly active: K | null;
  readonly onChange: (next: K | null) => void;
  readonly label: string;
}

/** A row of filter counters; clicking the selected counter clears the filter. */
export function KpiToggle<K extends string>({ items, active, onChange, label }: KpiToggleProps<K>) {
  return (
    <div role="group" aria-label={label} className="dw-kpis" data-testid="design.kpi-toggle">
      {items.map((item) => {
        const on = item.key === active;
        return (
          <button
            key={item.key}
            type="button"
            className={`dw-card dw-kpi${on ? ' dw-on' : ''}`}
            aria-pressed={on}
            onClick={() => onChange(on ? null : item.key)}
            data-testid={item.testId}
          >
            <b>{item.count}</b>
            <span>{item.label}</span>
          </button>
        );
      })}
    </div>
  );
}
