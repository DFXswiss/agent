export interface SegOption<K extends string> {
  readonly key: K;
  readonly label: string;
  readonly testId: string;
}

export interface SegProps<K extends string> {
  readonly options: readonly SegOption<K>[];
  readonly value: K;
  readonly onChange: (next: K) => void;
  readonly label: string;
}

/** A compact segmented control with the pod's travelling selection knob. */
export function Seg<K extends string>({ options, value, onChange, label }: SegProps<K>) {
  const selected = Math.max(
    0,
    options.findIndex((option) => option.key === value),
  );
  return (
    <div role="group" aria-label={label} className="dw-seg" data-testid="design.seg">
      {options.length > 0 && (
        <span
          className="dw-knob"
          aria-hidden="true"
          style={{ width: `calc((100% - 4px) / ${options.length})`, transform: `translateX(${selected * 100}%)` }}
        />
      )}
      {options.map((option) => {
        const on = option.key === value;
        return (
          <button
            key={option.key}
            type="button"
            className={on ? 'dw-on' : undefined}
            aria-pressed={on}
            onClick={() => onChange(option.key)}
            data-testid={option.testId}
          >
            {option.label}
          </button>
        );
      })}
    </div>
  );
}
