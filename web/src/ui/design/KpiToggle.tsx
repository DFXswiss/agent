import type { ReactNode } from 'react';

export interface KpiItem<K extends string> {
  readonly key: K;
  readonly label: string;
  readonly count: string;
  readonly testId: string;
  readonly dataCount: string;
}

export interface KpiToggleProps<K extends string> {
  readonly items: readonly KpiItem<K>[];
  readonly active: K | null;
  readonly onChange: (next: K | null) => void;
  readonly label: string;
  readonly testId: string;
}

export interface KpiButtonProps {
  readonly variant: 'tile' | 'counter';
  readonly active: boolean;
  readonly onClick: () => void;
  readonly dataCount: string | number;
  readonly testId: string;
  readonly children: ReactNode;
}

const COUNTER_BUTTON =
  'flex min-h-11 min-w-11 items-center gap-2 rounded border px-3 text-sm aria-pressed:border-blue-700 ' +
  'aria-pressed:bg-blue-50 aria-pressed:font-semibold border-gray-300';

/** The shared interactive surface of a home KPI tile and a compact task counter. */
export function KpiButton({ variant, active, onClick, dataCount, testId, children }: KpiButtonProps) {
  return (
    <button
      type="button"
      className={variant === 'tile' ? `dw-card dw-kpi${active ? ' dw-on' : ''}` : COUNTER_BUTTON}
      aria-pressed={active}
      onClick={onClick}
      data-testid={testId}
      data-count={dataCount}
    >
      {children}
    </button>
  );
}

/** A row of filter counters; clicking the selected counter clears the filter. */
export function KpiToggle<K extends string>({ items, active, onChange, label, testId }: KpiToggleProps<K>) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2" data-testid={testId}>
      {items.map((item) => {
        const on = item.key === active;
        return (
          <KpiButton
            key={item.key}
            variant="counter"
            active={on}
            onClick={() => onChange(on ? null : item.key)}
            testId={item.testId}
            dataCount={item.dataCount}
          >
            <span>{item.label}</span>
            <span className="font-semibold tabular-nums">{item.count}</span>
          </KpiButton>
        );
      })}
    </div>
  );
}
