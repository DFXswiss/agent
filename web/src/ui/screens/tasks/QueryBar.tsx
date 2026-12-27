// The query field of the task overview (ADR-906 section 6, work package WM-11): beside the simple filters, a text of
// the query language with completion of fields, operators, values and functions (`core/query/complete.ts`), its
// refusal with the place it concerns, and the saved filters of the organization (`core/query/filters.ts`): apply one,
// save the query as a new filter, and for an own filter save the query to it, rename it, share it or make it private,
// and delete it. Shown only while the hub has work management on.
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { complete } from '../../../core/query/complete';
import {
  changeFilter,
  deleteFilter,
  FILTER_KIND,
  loadFilters,
  saveFilter,
  type SavedFilter,
  selectFilters,
} from '../../../core/query/filters';
import { Names } from '../../../core/query/plan';
import type { QueryProblem } from '../../../core/query/search';
import { sendErrorCode } from '../../../core/tasks/send';
import { useStore } from '../../hooks/useStore';
import { Info, InfoRow } from '../../calm/Info';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { noneChosen, Picker } from '../../lists/Picker';
import type { RowProps } from '../../lists/WindowedList';
import { NO_REFS, useNewest } from './fieldkit';
import '../../../core/i18n/lazy/query';

const BUTTON = 'min-h-11 rounded border border-gray-300 px-4 text-sm disabled:opacity-50';
const INPUT = 'min-h-11 min-w-0 flex-1 rounded border border-gray-300 px-2 font-mono text-sm';
const CHOICE =
  'min-h-11 rounded border border-gray-300 px-3 text-left text-sm aria-pressed:border-blue-700 aria-pressed:bg-blue-50 disabled:opacity-50';
const ERRORS = new Set([
  'filter_name_taken',
  'filter_name_invalid',
  'names_unchecked',
  'not_found',
  'forbidden',
  'query_invalid',
]);

/** The saved filters `user` sees in `org`; reads them once. */
export function useFilters(org: string, user: string | null): readonly SavedFilter[] {
  const { app } = useAppEnv();
  useEffect(() => {
    loadFilters(app.tasks, org).catch(() => 0);
  }, [app, org]);
  const select = useMemo(() => selectFilters(org, user), [org, user]);
  return useStore(select, app.store);
}

/** The text of a refusal of the query: its code in words, with the character or the field it concerns. */
export function useProblemText(problem: QueryProblem | null): string | null {
  const { t } = useI18n();
  if (problem === null) return null;
  if (problem.field !== undefined) {
    const key = problem.code === 'operator' || problem.code === 'value' ? `${problem.code}.field` : problem.code;
    return t('query.problem.field', { problem: t(`query.code.${key}`), field: problem.field });
  }
  return t('query.problem.position', { problem: t(`query.code.${problem.code}`), position: problem.position + 1 });
}

export function QueryBar({
  org,
  userId,
  text,
  names,
  problem,
  pending,
  scanning,
  onApply,
}: {
  readonly org: string;
  readonly userId: string;
  /** The applied query (the address's fragment `#query=`; "" for none). */
  readonly text: string;
  /** The names the completion offers (those the query is resolved with). */
  readonly names: Names;
  readonly problem: QueryProblem | null;
  /** The keys the applied query writes are still being resolved by the hub. */
  readonly pending: boolean;
  /** The browser evaluates a part of the applied query over the loaded rows. */
  readonly scanning: boolean;
  readonly onApply: (text: string | null) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState(text);
  const [caret, setCaret] = useState(text.length);
  // the field follows the applied query (a saved filter applied, going back in the history, "Reset")
  const [shown, setShown] = useState(text);
  if (shown !== text) {
    setShown(text);
    setDraft(text);
    setCaret(text.length);
  }
  const problemText = useProblemText(problem);
  const completion = useMemo(() => complete(draft, Math.min(caret, draft.length), names), [draft, caret, names]);
  // an option replaces the word at the caret; the text after it stays as it is
  const insert = (option: string) => {
    const before = draft.slice(0, completion.start);
    setDraft(`${before}${option}${draft.slice(completion.end)}`);
    setCaret(before.length + option.length);
    input.current?.focus();
  };
  // the options are offered while the field or one of them has the focus: at rest the page shows no list of them
  // (ADR-796, C3 and C8 of a landing page). They float below the form, over what follows it, so opening and closing
  // them moves nothing on the page (a press on a control below the form lands where it was aimed); Tab goes from the
  // field through the options to "Apply query". Applying the query closes them, so its refusal, the note of the
  // browser's part and the saved filters below are seen; Escape closes them as well; the next input or move of the
  // caret opens them again
  const [focused, setFocused] = useState(false);
  const [closed, setClosed] = useState(false);
  const open = focused && !closed && completion.options.length > 0;
  const apply = () => {
    setClosed(true);
    onApply(draft.trim() === '' ? null : draft);
  };
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-labelledby={`${id}-label`} data-testid="query">
      <InfoRow
        info={
          <Info topic={t('query.label')} testId="query.info">
            {t('query.help')}
          </Info>
        }
      >
        <label id={`${id}-label`} htmlFor={`${id}-input`} className="text-sm font-medium">
          {t('query.label')}
        </label>
      </InfoRow>
      <form
        // the options float below the form: below the field and its buttons on a phone, never over "Apply query"
        className="relative flex min-w-0 flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          apply();
        }}
      >
        {/* a row of its own on a phone, so the query stays readable beside its buttons (ADR-906 section 10, "Phone") */}
        <div
          className="flex min-w-0 flex-1 basis-full sm:basis-0"
          onFocus={() => setFocused(true)}
          onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false);
          }}
          onKeyDown={(event) => {
            // Escape closes the open options and does nothing else; the focus stays in the field
            if (event.key !== 'Escape' || !open) return;
            event.preventDefault();
            event.stopPropagation();
            setClosed(true);
            input.current?.focus();
          }}
        >
          <input
            ref={input}
            id={`${id}-input`}
            className={INPUT}
            value={draft}
            placeholder={t('query.placeholder')}
            spellCheck={false}
            autoComplete="off"
            aria-describedby={problemText === null ? undefined : `${id}-problem`}
            aria-invalid={problemText !== null}
            onChange={(event) => {
              setDraft(event.target.value);
              setCaret(Number(event.target.selectionStart));
              setClosed(false);
            }}
            onSelect={(event) => {
              const moved = Number(event.currentTarget.selectionStart);
              if (moved !== caret) setClosed(false);
              setCaret(moved);
            }}
            data-testid="query.input"
          />
          {open && (
            <div
              role="group"
              aria-label={t('query.suggestions')}
              className="absolute left-0 right-0 top-full z-20 mt-1 flex flex-wrap gap-1 rounded-lg border border-gray-200 bg-white p-2 shadow"
              data-testid="query.suggestions"
            >
              {completion.options.map((option) => (
                <button
                  key={option}
                  type="button"
                  className="min-h-11 rounded border border-gray-200 px-2 font-mono text-xs md:min-h-8"
                  aria-label={t('query.suggestion', { option })}
                  // a pointer keeps the focus in the field (a browser that does not focus a pressed button would close the
                  // options before the click); the keyboard reaches each option by Tab
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => insert(option)}
                  data-testid="query.suggestion"
                >
                  {option}
                </button>
              ))}
            </div>
          )}
        </div>
        <button type="submit" className={BUTTON} data-testid="query.apply">
          {t('query.apply')}
        </button>
        {text !== '' && (
          <button type="button" className={BUTTON} onClick={() => onApply(null)} data-testid="query.clear">
            {t('query.clear')}
          </button>
        )}
      </form>
      {problemText !== null && (
        <p id={`${id}-problem`} role="alert" className="text-sm text-red-800" data-testid="query.problem">
          {problemText}
        </p>
      )}
      {scanning && (
        <p className="text-xs text-gray-700" data-testid="query.scan">
          {t('query.scan')}
        </p>
      )}
      {/* only a text that is a query now can be saved (the agent tool's `task filter save` refuses any other) */}
      <SavedFilters
        org={org}
        userId={userId}
        text={text}
        names={names}
        savable={text !== '' && problem === null && !pending}
        onApply={onApply}
      />
    </section>
  );
}

/** The loaded rows a query passed over because a field it reads is locked for the reader (nothing for none). */
export function QueryLocked({ count }: { readonly count: number }) {
  const { t } = useI18n();
  if (count === 0) return null;
  return (
    <p role="status" className="text-sm text-amber-800" data-testid="query.locked">
      {t('query.locked', { count })}
    </p>
  );
}

/** One saved filter to choose (a row of the `Picker`). */
interface FilterChoice {
  readonly filter: SavedFilter;
  readonly text: string;
  readonly pressed: boolean;
  readonly disabled: boolean;
  readonly pick: () => void;
}

function FilterRow({ item }: RowProps<FilterChoice>) {
  return (
    <button
      type="button"
      className={CHOICE}
      aria-pressed={item.pressed}
      disabled={item.disabled}
      onClick={item.pick}
      data-testid="query.filters.option"
      data-filter={item.filter.id}
    >
      {item.text}
    </button>
  );
}

/** The form of a name: a new filter of the applied query, or a new name of the own filter `filter`. */
type Naming =
  | { readonly kind: 'save-as'; readonly name: string; readonly shared: boolean }
  | { readonly kind: 'rename'; readonly name: string; readonly shared: boolean; readonly filter: string };

/** The saved filters (module comment): the applied one is the one whose query the field holds. */
export function SavedFilters({
  org,
  userId,
  text,
  names,
  savable,
  onApply,
}: {
  readonly org: string;
  readonly userId: string;
  readonly text: string;
  /** The names the applied query is resolved with (`saveFilter` checks it with them). */
  readonly names: Names;
  /** The applied text is a query the page applies now (no refusal, no key still resolving). */
  readonly savable: boolean;
  readonly onApply: (text: string | null) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const id = useId();
  const filters = useFilters(org, userId);
  const [chosenId, setChosenId] = useState<string | null>(null);
  const chosen = filters.find((item) => item.id === chosenId && item.query === text) ?? null;
  const own = chosen !== null && chosen.author === userId;
  const newest = useNewest(org, FILTER_KIND, own ? [chosen.id] : NO_REFS);
  const [named, setNaming] = useState<Naming | null>(null);
  // a rename form belongs to the own filter it was opened for: once another query or filter is applied it is closed
  const naming = named?.kind === 'rename' && !(own && named.filter === chosen.id) ? null : named;
  if (naming !== named) setNaming(null);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const blocked = busy || (own && newest.status !== 'ready');
  const run = async (action: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true);
    setCode(null);
    try {
      await action();
      return true;
    } catch (failure) {
      setCode(sendErrorCode(failure));
      return false;
    } finally {
      setBusy(false);
    }
  };
  const textOf = (item: SavedFilter): string =>
    item.author === userId
      ? item.shared
        ? t('query.filters.own-shared', { name: item.name })
        : item.name
      : t('query.filters.shared', { name: item.name });
  const submit = async (form: Naming) => {
    const done = await run(async () => {
      if (form.kind === 'rename') await changeFilter(app.tasks, org, form.filter, { name: form.name });
      else setChosenId(await saveFilter(app.tasks, org, { name: form.name, shared: form.shared, query: text }, names));
    });
    if (done) setNaming(null);
  };
  const error = code === null ? null : ERRORS.has(code) ? t(`query.error.${code}`) : t('query.error.other', { code });
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="query.filters">
      <span id={`${id}-filters`} className="text-sm">
        {t('query.filters.label')}
      </span>
      {chosen !== null && (
        <p className="text-sm font-medium" aria-current="true" data-testid="query.filters.applied">
          {t('query.filters.applied', { name: textOf(chosen) })}
        </p>
      )}
      {/* the saved filters as the shared searchable Picker (at most PICKER_LIMIT at a time, ADR-086 section 1) */}
      <div
        role="group"
        aria-labelledby={`${id}-filters`}
        className="flex flex-col gap-1 sm:max-w-xs"
        data-testid="query.filters.list"
      >
        {filters.length === 0 ? (
          <p className="text-xs text-gray-700" data-testid="query.filters.none">
            {t('query.filters.none')}
          </p>
        ) : (
          <Picker
            items={filters.map((item): FilterChoice => ({
              filter: item,
              text: textOf(item),
              pressed: item === chosen,
              disabled: busy,
              pick: () => {
                setNaming(null);
                setConfirm(false);
                setChosenId(item.id);
                onApply(item.query === '' ? null : item.query);
              },
            }))}
            getKey={(item) => item.filter.id}
            text={(item) => item.filter.name}
            Row={FilterRow}
            testId="query.filters.picker"
            label={t('query.filters.label')}
            chosen={noneChosen}
          />
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        {savable && naming === null && (
          <button
            type="button"
            className={BUTTON}
            disabled={busy}
            onClick={() => setNaming({ kind: 'save-as', name: '', shared: false })}
            data-testid="query.filters.save-as"
          >
            {t('query.filters.save-as')}
          </button>
        )}
        {own && (
          <>
            <button
              type="button"
              className={BUTTON}
              disabled={blocked}
              onClick={() => setNaming({ kind: 'rename', name: chosen.name, shared: chosen.shared, filter: chosen.id })}
              data-testid="query.filters.rename"
            >
              {t('query.filters.rename')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={blocked}
              onClick={() => void run(() => changeFilter(app.tasks, org, chosen.id, { shared: !chosen.shared }))}
              data-testid="query.filters.share"
            >
              {t(chosen.shared ? 'query.filters.make-private' : 'query.filters.make-shared')}
            </button>
            <button
              type="button"
              className={BUTTON}
              disabled={blocked}
              onClick={() => setConfirm(true)}
              data-testid="query.filters.delete"
            >
              {t('query.filters.delete')}
            </button>
          </>
        )}
      </div>
      {naming !== null && (
        <form
          className="flex min-w-0 flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void submit(naming);
          }}
          data-testid="query.filters.form"
        >
          <label className="flex min-w-0 flex-col gap-1 text-sm">
            {t('query.filters.name')}
            <input
              className={INPUT}
              value={naming.name}
              maxLength={200}
              onChange={(event) => setNaming({ ...naming, name: event.target.value })}
              data-testid="query.filters.name"
            />
          </label>
          {naming.kind === 'save-as' && (
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={naming.shared}
                onChange={(event) => setNaming({ ...naming, shared: event.target.checked })}
                data-testid="query.filters.shared"
              />
              {t('query.filters.share')}
            </label>
          )}
          <button type="submit" className={BUTTON} disabled={busy} data-testid="query.filters.submit">
            {t('query.filters.save')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setNaming(null)} data-testid="query.filters.cancel">
            {t('query.filters.cancel')}
          </button>
        </form>
      )}
      {confirm && own && (
        <div
          className="flex flex-wrap items-center gap-2"
          role="alertdialog"
          aria-labelledby={`${id}-confirm`}
          data-testid="query.filters.confirm"
        >
          <p id={`${id}-confirm`} className="text-sm">
            {t('query.filters.confirm', { name: chosen.name })}
          </p>
          <button
            type="button"
            className={BUTTON}
            disabled={blocked}
            onClick={() =>
              void run(async () => {
                await deleteFilter(app.tasks, org, chosen.id);
                setConfirm(false);
                setChosenId(null);
              })
            }
            data-testid="query.filters.confirm-delete"
          >
            {t('query.filters.delete')}
          </button>
          <button type="button" className={BUTTON} onClick={() => setConfirm(false)} data-testid="query.filters.keep">
            {t('query.filters.cancel')}
          </button>
        </div>
      )}
      {error !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="query.filters.error">
          {error}
        </p>
      )}
    </div>
  );
}
