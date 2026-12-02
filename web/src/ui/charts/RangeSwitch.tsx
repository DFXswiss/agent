// The range switch of a time-series chart (06-web.md sections 9.1 and 12.3): one button per range as a radio group, the
// arrow keys move the choice and the focus. The charts of the monitoring screen and the course of "net free" on "My
// subscriptions" use it.
import type { KeyboardEvent } from 'react';
import type { Range } from '../../core/monitoring/series';
import { useI18n } from '../i18n';

export function RangeSwitch(props: {
  readonly ranges: readonly Range[];
  readonly value: Range;
  readonly onChange: (id: string) => void;
  /** The prefix of the buttons' test IDs (`<testId>.<range id>`). */
  readonly testId: string;
}) {
  const { t } = useI18n();
  const { ranges, value, onChange } = props;
  // arrow keys move the choice and the focus (a radio group, 06-web.md section 12.3)
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const index = (ranges.indexOf(value) + step + ranges.length) % ranges.length;
    onChange(ranges[index]!.id);
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    buttons[index]!.focus();
  };
  return (
    <div role="radiogroup" aria-label={t('monitoring.range.label')} className="flex flex-wrap gap-1" onKeyDown={keys}>
      {ranges.map((item) => (
        <button
          key={item.id}
          type="button"
          role="radio"
          aria-checked={item.id === value.id}
          tabIndex={item.id === value.id ? 0 : -1}
          className={`min-h-11 min-w-11 rounded border px-2 text-sm ${item.id === value.id ? 'border-blue-700 bg-blue-700 text-white' : 'border-gray-300'}`}
          onClick={() => onChange(item.id)}
          data-testid={`${props.testId}.${item.id}`}
        >
          {t(`monitoring.range.${item.id}`)}
        </button>
      ))}
    </div>
  );
}
