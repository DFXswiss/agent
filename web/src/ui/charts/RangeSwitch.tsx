// The range switch of a time-series chart (06-web.md sections 9.1 and 12.3): one button per range as a radio group, the
// arrow keys move the choice and the focus (one tab stop: the chosen button, else the first). The charts of the
// monitoring screen and the course of "net free" on "My subscriptions" use it with the monitoring's ranges, and the
// start page once for all its charts (`PeriodFilter`, ADR-3861); the cost monitoring (06-web.md section 9.3) uses it
// for its period and its bucket, with a name and words of its own.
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
  /** How the ranges stand: side by side and in a second row where they do not fit (the default), always in one row (the
   *  header, whose bar has no second one), or one below the other (a menu). */
  readonly layout?: 'flex-wrap' | 'flex-nowrap' | 'flex-col';
  /** The padding at the sides of each range (default: 12 px). */
  readonly padding?: string;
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
    // one segmented control of the DFX Work design (`calm/Segmented`, 06-web.md section 12.3a): the ranges on one
    // sunken track as wide as their labels, the chosen one raised on the surface; it wraps only where the row is too
    // narrow for it, never stretched
    <div
      role="radiogroup"
      aria-label={props.label ?? t('monitoring.range.label')}
      className={`inline-flex w-max max-w-full shrink-0 grow-0 self-start rounded bg-gray-100 p-0.5 ${
        props.layout ?? 'flex-wrap'
      }`}
      onKeyDown={keys}
    >
      {ranges.map((item, index) => (
        <button
          key={item.id}
          type="button"
          role="radio"
          aria-checked={index === chosen}
          tabIndex={index === stop ? 0 : -1}
          className={`inline-flex min-h-11 min-w-11 items-center justify-center whitespace-nowrap rounded-[6px] text-sm font-medium focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-9 ${props.padding ?? 'px-3'} ${
            index === chosen ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-600 hover:text-gray-900'
          }`}
          onClick={() => onChange(item.id)}
          data-testid={`${props.testId}.${item.id}`}
        >
          {text(item.id)}
        </button>
      ))}
    </div>
  );
}
