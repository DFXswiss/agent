// The field "To-dos" of the form "New task" (`core/tasks/orderTodos.ts`, docs/platform/pull-request-records.md, "How
// the to-do list is built"): the person lists the task's first to-dos with its order. The composer shows it only while
// the hub has the switch `task_todos` on. A text is added with the button or with Enter in its field (Enter there never
// sends the task) and removed with its own button; the field takes the limits of every to-do (not empty, at most
// `TODO_MAX` characters). At `MAX_ORDER_TODOS` to-dos the field for another one gives way to a sentence that says the
// limit and where more are added.
import { type KeyboardEvent, useId, useState } from 'react';
import { TODO_MAX, todoValid } from '../../core/records/sealed';
import { MAX_ORDER_TODOS } from '../../core/tasks/orderTodos';
import { Info } from '../calm/Info';
import { useI18n } from '../i18n';

export function OrderTodos({
  value,
  onChange,
  disabled,
  testId,
}: {
  readonly value: readonly string[];
  readonly onChange: (next: readonly string[]) => void;
  readonly disabled: boolean;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const field = useId();
  const label = useId();
  const [text, setText] = useState('');
  const full = value.length >= MAX_ORDER_TODOS;
  // a text over the limit of a to-do (the field's `maxLength` counts UTF-16 units, the limit counts characters)
  const tooLong = text.trim() !== '' && !todoValid(text);
  const add = () => {
    if (disabled || full || !todoValid(text)) return;
    onChange([...value, text.trim()]);
    setText('');
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    // Enter adds the to-do; it never submits the form, which would send the task
    if (event.key !== 'Enter') return;
    event.preventDefault();
    add();
  };
  return (
    <fieldset className="flex flex-col gap-2" disabled={disabled} aria-labelledby={label} data-testid={testId}>
      <legend className="flex items-center gap-x-1 text-sm font-semibold">
        <span id={label}>{t('home.todos.label')}</span>
        <Info topic={t('home.todos.label')} testId={`${testId}.info`}>
          {t('home.todos.hint', { max: MAX_ORDER_TODOS })}
        </Info>
      </legend>
      <p className="text-sm text-gray-700" data-testid={`${testId}.sealed`}>
        {t('home.todos.sealed')}
      </p>
      {value.length > 0 && (
        <ol className="flex list-decimal flex-col gap-1 pl-6" data-testid={`${testId}.list`}>
          {value.map((item, index) => (
            <li key={`${index} ${item}`} data-testid={`${testId}.item`}>
              <span className="flex items-center gap-2">
                <span className="min-w-0 flex-1 break-words">{item}</span>
                <button
                  type="button"
                  className="min-h-11 rounded border border-gray-300 px-3 text-sm"
                  aria-label={t('home.todos.remove.label', { text: item })}
                  onClick={() => onChange(value.filter((_, at) => at !== index))}
                  data-testid={`${testId}.remove`}
                >
                  {t('home.todos.remove')}
                </button>
              </span>
            </li>
          ))}
        </ol>
      )}
      {full ? (
        <p role="status" className="text-sm text-gray-700" data-testid={`${testId}.limit`}>
          {t('home.todos.limit', { max: MAX_ORDER_TODOS })}
        </p>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={field} className="sr-only">
            {t('home.todos.new')}
          </label>
          <input
            id={field}
            className="min-h-11 min-w-0 flex-1 rounded border border-gray-300 p-2"
            placeholder={t('home.todos.new')}
            value={text}
            maxLength={TODO_MAX}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={onKeyDown}
            data-testid={`${testId}.text`}
          />
          <button
            type="button"
            className="min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50"
            disabled={!todoValid(text)}
            onClick={add}
            data-testid={`${testId}.add`}
          >
            {t('home.todos.add')}
          </button>
        </div>
      )}
      {!full && tooLong && (
        <p role="alert" className="text-sm text-red-800" data-testid={`${testId}.too-long`}>
          {t('home.todos.too_long', { max: TODO_MAX })}
        </p>
      )}
    </fieldset>
  );
}
