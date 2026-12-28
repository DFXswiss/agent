// The one choice of a form field, bounded like the `Picker`: up to `PICKER_LIMIT` options are the native select, more of
// them a field that is searched. That field is a combobox: closed it shows the chosen name; a click, a touch, an arrow
// key, Enter or typing opens its choices below it, at most `PICKER_LIMIT` that match, the chosen one named and the
// number of matches said. The arrow keys move, Enter chooses, Escape closes only the choices and not the dialog around
// the field. Opened, the chosen option is the marked one where it is among the options shown, and else none is: Enter
// changes a choice only after an arrow key or a search, since some fields save at once. A live update of the options
// never moves the mark to another one: when the marked option is gone, none is marked. The choices stand in the flow
// of the page, so no card or dialog cuts them off; in a row of filters they lie over what follows (`overlay`), so the
// fields beside it stay where they are. The label of the field leads to it by `htmlFor` and stands beside it, never
// around it: a label around it would take in the choices. Options of one name carry a number in either form
// ("Team 1 – no. 2", `choices.ts`), so each of them can be told apart, searched and chosen.
import '../../core/i18n/lazy/lists';
import { type KeyboardEvent, type ReactNode, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useI18n } from '../i18n';
import { type Choices, useChoices } from './choices';
import { PICKER_LIMIT, useChosenText, useMatchNote } from './Picker';

type Attributes = Readonly<Record<`data-${string}`, string>>;

export interface PickerOption {
  readonly value: string;
  readonly label: string;
  /** Shown, but not to be chosen. */
  readonly disabled?: boolean;
  /** What the option belongs to (an organization): its group in the native select, before its name in the
   *  searched one. */
  readonly group?: string;
  /** The tooltip of the option. */
  readonly title?: string;
  /** Data attributes of the option. */
  readonly attributes?: Attributes;
}

export interface PickerSelectProps {
  /** The ID the field's label names; a field named by `label` needs none. */
  readonly id?: string;
  readonly options: readonly PickerOption[];
  readonly value: string;
  readonly onChange: (value: string) => void;
  /** The test id of the field; its choices are `<testId>.option`, `.list`, `.chosen`, and the notes of the `Picker`. */
  readonly testId: string;
  readonly className: string;
  readonly disabled?: boolean;
  readonly invalid?: boolean;
  /** The accessible name where no label names the field. */
  readonly label?: string;
  /** The ID of the text that describes the field. */
  readonly describedBy?: string;
  readonly autoFocus?: boolean;
  /** The choices lie over what follows the field instead of moving it (module comment). */
  readonly overlay?: boolean;
  /** Data attributes of the field. */
  readonly attributes?: Attributes;
}

const optionKey = (option: PickerOption): string => option.value;
const optionText = (option: PickerOption): string =>
  option.group === undefined ? option.label : `${option.group} – ${option.label}`;

/** The options of the native select, neighbours of one group together. */
function nativeOptions(options: readonly PickerOption[], choices: Choices<PickerOption>): readonly ReactNode[] {
  const parts: { readonly first: PickerOption; readonly items: ReactNode[] }[] = [];
  for (const option of options) {
    if (parts.length === 0 || parts.at(-1)!.first.group !== option.group) parts.push({ first: option, items: [] });
    parts.at(-1)!.items.push(
      <option
        key={option.value}
        value={option.value}
        disabled={option.disabled}
        title={option.title}
        {...option.attributes}
      >
        {choices.named(option, option.label)}
      </option>,
    );
  }
  return parts.map(({ first, items }) =>
    first.group === undefined ? (
      items
    ) : (
      <optgroup key={first.value} label={first.group}>
        {items}
      </optgroup>
    ),
  );
}

export function PickerSelect(props: PickerSelectProps) {
  const choices = useChoices(props.options, optionKey, optionText);
  if (props.options.length > PICKER_LIMIT) return <SearchedSelect {...props} choices={choices} />;
  return (
    <select
      id={props.id}
      className={props.className}
      value={props.value}
      disabled={props.disabled}
      aria-invalid={props.invalid}
      aria-label={props.label}
      aria-describedby={props.describedBy}
      autoFocus={props.autoFocus}
      onChange={(event) => props.onChange(event.target.value)}
      data-testid={props.testId}
      {...props.attributes}
    >
      {nativeOptions(props.options, choices)}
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
  label,
  describedBy,
  autoFocus,
  overlay = false,
  attributes,
  choices,
}: PickerSelectProps & { readonly choices: Choices<PickerOption> }) {
  const { t } = useI18n();
  const base = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  // the value of the option the keys are at, null for none; its place follows from the options shown
  const [active, setActive] = useState<string | null>(null);
  // a field that is disabled while it is open closes, and stays closed when it can be used again
  if (open && disabled) setOpen(false);
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const pressed = useRef(false);
  const matches = useMemo(() => choices.find(query), [choices, query]);
  const shown = matches.slice(0, PICKER_LIMIT);
  const note = useMatchNote()(shown.length, matches.length);
  const chosenText = useChosenText();
  const chosen = options.find((option) => option.value === value);
  const nameOf = (option: PickerOption): string => choices.named(option, optionText(option));
  const name = chosen === undefined ? '' : nameOf(chosen);
  // as wide as its longest option within a bound, like a native select, where the layout leaves the width to it
  const size = Math.min(40, Math.max(20, ...options.map((option) => nameOf(option).length)));
  const marked = shown.findIndex((option) => option.value === active);
  const optionId = (index: number) => `${base}-option-${index}`;
  const show = (text: string) => {
    setQuery(text);
    // a search marks its first match, the open list its chosen option or none (module comment)
    setActive(text.trim() === '' ? value : (choices.find(text)[0]?.value ?? null));
    setOpen(true);
  };
  const close = () => setOpen(false);
  const choose = (option: PickerOption | undefined) => {
    if (option === undefined || option.disabled === true) return;
    close();
    if (option.value !== value) onChange(option.value);
  };
  // the name in the closed field is selected while the field has the focus, so a text that comes without a key (pasted,
  // dictated, from a phone's keyboard) takes its place and is searched alone
  useEffect(() => {
    if (!open && document.activeElement === input.current) input.current!.select();
  }, [open, name]);
  // the marked option stays in the window while the keys move it
  useEffect(() => {
    // jsdom has no `scrollIntoView`
    if (open && marked >= 0) list.current!.children[marked]!.scrollIntoView?.({ block: 'nearest' });
  }, [open, marked]);
  // a press beside the open choices closes them once it is over: closed at once, what follows them would move up under
  // the pointer and the click would miss it; a key ends a press whose release never came (outside the window, a drag)
  useEffect(() => {
    if (!open) return;
    const press = (event: MouseEvent) => {
      pressed.current = !box.current!.contains(event.target as Node);
    };
    const release = () => {
      if (pressed.current) setTimeout(() => setOpen(false));
      pressed.current = false;
    };
    const keyed = (event: globalThis.KeyboardEvent) => {
      if (pressed.current && !box.current!.contains(event.target as Node)) setOpen(false);
      pressed.current = false;
    };
    document.addEventListener('mousedown', press, true);
    document.addEventListener('mouseup', release, true);
    document.addEventListener('keydown', keyed, true);
    return () => {
      document.removeEventListener('mousedown', press, true);
      document.removeEventListener('mouseup', release, true);
      document.removeEventListener('keydown', keyed, true);
      pressed.current = false;
    };
  }, [open]);
  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) show('');
      else {
        const next = event.key === 'ArrowDown' ? shown[marked + 1] : shown[marked - 1];
        setActive((next ?? shown.at(event.key === 'ArrowDown' ? 0 : -1))?.value ?? null);
      }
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
    <div ref={box} className="relative flex min-w-0 max-w-full flex-col gap-1">
      <div className="relative flex min-w-0 flex-col">
        <input
          ref={input}
          id={id}
          type="text"
          size={size}
          role="combobox"
          className={`${className} w-full min-w-0 !pr-8`}
          value={open ? query : name}
          placeholder={open ? t('lists.picker.search') : ''}
          disabled={disabled}
          autoComplete="off"
          spellCheck={false}
          aria-invalid={invalid}
          aria-label={label}
          aria-describedby={describedBy}
          autoFocus={autoFocus}
          aria-expanded={open}
          aria-autocomplete="list"
          aria-controls={`${base}-list`}
          {...(open && marked >= 0 && { 'aria-activedescendant': optionId(marked) })}
          onChange={(event) => show(event.target.value)}
          onFocus={(event) => event.target.select()}
          onClick={() => {
            if (!open) show('');
          }}
          onBlur={() => {
            if (!pressed.current) close();
          }}
          onKeyDown={onKey}
          data-value={value}
          data-testid={testId}
          {...attributes}
        />
        <span aria-hidden="true" className="pointer-events-none absolute inset-y-0 right-3 flex items-center">
          ▾
        </span>
      </div>
      {open && (
        // the field keeps the focus: a press on a choice does not blur it before the choice acts
        <div
          className={`flex min-w-0 flex-col gap-1 rounded border border-gray-300 bg-white p-2 text-sm font-normal text-gray-900 ${overlay ? 'absolute inset-x-0 top-full z-20 mt-1 shadow-lg' : ''}`}
          onMouseDown={(event) => event.preventDefault()}
        >
          {name !== '' && (
            <p className="px-2 text-gray-700 [overflow-wrap:anywhere]" data-testid={`${testId}.chosen`}>
              {chosenText([name])}
            </p>
          )}
          <ul
            ref={list}
            id={`${base}-list`}
            role="listbox"
            aria-label={t('lists.picker.choices')}
            data-testid={`${testId}.list`}
          >
            {shown.map((option, index) => (
              <li
                key={option.value}
                id={optionId(index)}
                role="option"
                aria-selected={option.value === value}
                aria-disabled={option.disabled === true}
                title={option.title}
                className={`flex min-h-11 items-center rounded px-2 [overflow-wrap:anywhere] ${option.disabled === true ? 'text-gray-600' : 'cursor-pointer hover:bg-gray-100'} ${option.value === value ? 'font-medium' : ''} ${index === marked ? 'bg-gray-100 outline outline-2 -outline-offset-2 outline-blue-700' : ''}`}
                onClick={() => choose(option)}
                data-value={option.value}
                data-testid={`${testId}.option`}
                {...option.attributes}
              >
                {nameOf(option)}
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
