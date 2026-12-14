// The range switch of a time-series chart (06-web.md sections 9.1 and 12.3): one button per range as a radio group, the
// arrow keys move the choice and the focus (one tab stop: the chosen button, else the first). The charts of the
// monitoring screen and the course of "net free" on "My subscriptions" use it with the monitoring's ranges; the cost
// monitoring (06-web.md section 9.3) uses it for its period and its bucket, with a name and words of its own.
import '../../core/i18n/lazy/monitoring';
import type { KeyboardEvent } from 'react';
import type { Range } from '../../core/monitoring/series';
import { useI18n } from '../i18n';

export function RangeSwitch(props: {
  readonly ranges: readonly Range[];
  /** The chosen range; null while none is (the first button is then the tab stop). */
  readonly value: Range | null;
  readonly onChange: (id: string) => void;
  /** The prefix of the buttons' test IDs (`<testId>.<range id>`). */
  readonly testId: string;
  /** The group's accessible name (default: the monitoring's name of its ranges). */
  readonly label?: string;
  /** A range in words (default: the monitoring's words of its ranges). */
  readonly text?: (id: string) => string;
}) {
  const { t } = useI18n();
  const { ranges, value, onChange } = props;
  const text = props.text ?? ((id: string) => t(`monitoring.range.${id}`));
  const chosen = value === null ? -1 : ranges.findIndex((item) => item.id === value.id);
  const stop = Math.max(chosen, 0);
  // arrow keys move the choice and the focus (a radio group, 06-web.md section 12.3)
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const index = (stop + step + ranges.length) % ranges.length;
    onChange(ranges[index]!.id);
    const buttons = event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="radio"]');
    buttons[index]!.focus();
  };
  return (
    <div
      role="radiogroup"
      aria-label={props.label ?? t('monitoring.range.label')}
      className="flex flex-wrap gap-1"
      onKeyDown={keys}
    >
      {ranges.map((item, index) => (
        <button
          key={item.id}
          type="button"
          role="radio"
          aria-checked={index === chosen}
          tabIndex={index === stop ? 0 : -1}
          className={`min-h-11 min-w-11 rounded border px-2 text-sm ${index === chosen ? 'border-blue-700 bg-blue-700 text-white' : 'border-gray-300'}`}
          onClick={() => onChange(item.id)}
          data-testid={`${props.testId}.${item.id}`}
        >
          {text(item.id)}
        </button>
      ))}
    </div>
  );
}
