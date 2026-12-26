// The one choice of a form field, bounded like the `Picker`: up to `PICKER_LIMIT` options are the native select, more of
// them a field that is searched. That field is a combobox: closed it shows the chosen name; a click, a touch, an arrow
// key, Enter or typing opens its choices below it, at most `PICKER_LIMIT` that match, the chosen one named and the
// number of matches said. The arrow keys move, Enter chooses, Escape closes only the choices and not the dialog around
// the field. The choices stand in the flow of the page, so no card or dialog cuts them off. The label of the field
// leads to it by `htmlFor` and stands beside it, never around it: a label around it would take in the choices.
import '../../core/i18n/lazy/lists';
import { type KeyboardEvent, useId, useState } from 'react';
import { useI18n } from '../i18n';
import { PICKER_LIMIT, useChosenText, useMatches, useMatchNote } from './Picker';

export interface PickerOption {
  readonly value: string;
  readonly label: string;
  /** Shown, but not to be chosen. */
  readonly disabled?: boolean;
}

export interface PickerSelectProps {
  /** The ID the field's label names. */
  readonly id: string;
  readonly options: readonly PickerOption[];
  readonly value: string;
  readonly onChange: (value: string) => void;
  /** The test id of the field; its choices are `<testId>.option`, `.list`, `.chosen`, and the notes of the `Picker`. */
  readonly testId: string;
  readonly className: string;
  readonly disabled?: boolean;
  readonly invalid?: boolean;
}

const optionText = (option: PickerOption): string => option.label;

export function PickerSelect(props: PickerSelectProps) {
  if (props.options.length > PICKER_LIMIT) return <SearchedSelect {...props} />;
  return (
    <select
      id={props.id}
      className={props.className}
      value={props.value}
      disabled={props.disabled}
      aria-invalid={props.invalid}
      onChange={(event) => props.onChange(event.target.value)}
      data-testid={props.testId}
    >
      {props.options.map((option) => (
        <option key={option.value} value={option.value} disabled={option.disabled}>
          {option.label}
        </option>
      ))}
    </select>
  );
}

function SearchedSelect({
  id,
  options,
  value,
  onChange,
  testId,
  className,
  disabled = false,
  invalid,
}: PickerSelectProps) {
  const { t } = useI18n();
  const base = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const matches = useMatches(options, optionText, query);
  const shown = matches.slice(0, PICKER_LIMIT);
  const note = useMatchNote()(shown.length, matches.length);
  const chosenText = useChosenText();
  const name = options.find((option) => option.value === value)?.label ?? '';
  // a list that got shorter while it is open (an account gone) keeps its marked choice within it
  const marked = Math.min(active, shown.length - 1);
  const optionId = (index: number) => `${base}-option-${index}`;
  const show = (text: string) => {
    setQuery(text);
    setActive(0);
    setOpen(true);
  };
  const close = () => setOpen(false);
  const choose = (option: PickerOption | undefined) => {
    if (option === undefined || option.disabled === true) return;
    close();
    if (option.value !== value) onChange(option.value);
  };
  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) show('');
      else if (shown.length > 0)
        setActive((marked + (event.key === 'ArrowDown' ? 1 : shown.length - 1)) % shown.length);
    } else if (event.key === 'Enter') {
      // never sends the form the field stands in
      event.preventDefault();
      if (open) choose(shown[marked]);
      else show('');
    } else if (event.key === 'Escape' && open) {
      // the choices close first; the dialog around the field closes on the next Escape
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (!open && event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
      // typing starts a search in place of the chosen name; the space bar only opens the choices
      if (event.key === ' ') event.preventDefault();
      show('');
    }
  };
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="relative flex min-w-0 flex-col">
        <input
          id={id}
          type="text"
          role="combobox"
          className={`${className} w-full min-w-0 !pr-8`}
          value={open ? query : name}
          placeholder={open ? t('lists.picker.search') : ''}
          disabled={disabled}
          autoComplete="off"
          spellCheck={false}
          aria-invalid={invalid}
          aria-expanded={open}
          aria-autocomplete="list"
          aria-controls={`${base}-list`}
          {...(open && shown.length > 0 && { 'aria-activedescendant': optionId(marked) })}
          onChange={(event) => show(event.target.value)}
          onClick={() => {
            if (!open) show('');
          }}
          onBlur={close}
          onKeyDown={onKey}
          data-value={value}
          data-testid={testId}
        />
        <span aria-hidden="true" className="pointer-events-none absolute inset-y-0 right-3 flex items-center">
          ▾
        </span>
      </div>
      {open && (
        // the field keeps the focus: a press on a choice does not blur it before the choice acts
        <div
          className="flex min-w-0 flex-col gap-1 rounded border border-gray-300 bg-white p-2 text-sm font-normal text-gray-900"
          onMouseDown={(event) => event.preventDefault()}
        >
          {name !== '' && (
            <p className="px-2 text-gray-700 [overflow-wrap:anywhere]" data-testid={`${testId}.chosen`}>
              {chosenText([name])}
            </p>
          )}
          <ul id={`${base}-list`} role="listbox" aria-label={t('lists.picker.choices')} data-testid={`${testId}.list`}>
            {shown.map((option, index) => (
              <li
                key={option.value}
                id={optionId(index)}
                role="option"
                aria-selected={option.value === value}
                aria-disabled={option.disabled === true}
                className={`flex min-h-11 items-center rounded px-2 [overflow-wrap:anywhere] ${option.disabled === true ? 'text-gray-600' : 'cursor-pointer hover:bg-gray-100'} ${option.value === value ? 'font-medium' : ''} ${index === marked ? 'bg-gray-100 outline outline-2 -outline-offset-2 outline-blue-700' : ''}`}
                onClick={() => choose(option)}
                data-value={option.value}
                data-testid={`${testId}.option`}
              >
                {option.label}
              </li>
            ))}
          </ul>
          <p className="px-2 text-gray-700" data-testid={`${testId}.${note.id}`}>
            {note.text}
          </p>
        </div>
      )}
      {/* said after every key; mounted all the time, so the first note is said as well */}
      <span aria-live="polite" className="sr-only">
        {open ? note.text : ''}
      </span>
    </div>
  );
}
