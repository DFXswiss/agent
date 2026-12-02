// The range switch of a time-series chart (06-web.md sections 9.1 and 12.3): one button per range as a radio group, the
// arrow keys move the choice and the focus. The charts of the monitoring screen and the course of "net free" on "My
// subscriptions" use it. Its radio group, `Choices`, also serves the RAM | CPU switch of the device load (DEVICE-LOAD).
import { useMemo, type KeyboardEvent } from 'react';
import type { Range } from '../../core/monitoring/series';
import { useI18n } from '../i18n';

/** A choice of one of a few fixed options as a radio group of buttons; arrow keys move the choice and the focus. */
export function Choices<T extends string>(props: {
  readonly label: string;
  readonly options: readonly { readonly id: T; readonly label: string; readonly testId: string }[];
  readonly value: T;
  readonly onChange: (id: T) => void;
}) {
  const { options, value, onChange } = props;
  // arrow keys move the choice and the focus (a radio group, 06-web.md section 12.3)
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const index = (options.findIndex((option) => option.id === value) + step + options.length) % options.length;
    onChange(options[index]!.id);
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    buttons[index]!.focus();
  };
  return (
    <div role="radiogroup" aria-label={props.label} className="flex flex-wrap gap-1" onKeyDown={keys}>
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          role="radio"
          aria-checked={option.id === value}
          tabIndex={option.id === value ? 0 : -1}
          className={`min-h-11 min-w-11 rounded border px-2 text-sm ${option.id === value ? 'border-blue-700 bg-blue-700 text-white' : 'border-gray-300'}`}
          onClick={() => onChange(option.id)}
          data-testid={option.testId}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function RangeSwitch(props: {
  readonly ranges: readonly Range[];
  readonly value: Range;
  readonly onChange: (id: string) => void;
  /** The prefix of the buttons' test IDs (`<testId>.<range id>`). */
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { ranges, testId } = props;
  const options = useMemo(
    () =>
      ranges.map((item) => ({ id: item.id, label: t(`monitoring.range.${item.id}`), testId: `${testId}.${item.id}` })),
    [ranges, testId, t],
  );
  return (
    <Choices label={t('monitoring.range.label')} options={options} value={props.value.id} onChange={props.onChange} />
  );
}
