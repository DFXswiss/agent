// The search and "Create" of the header (ADR-906 section 10, "Top bar"; work package WM-18), loaded on first use by the
// header item `shell/header/work.tsx` while the hub has work management on.
//
// **The search** (`core/work/search.ts`) is a combobox: what the person types is a key, a number or a title. A key is
// resolved through the hub (`useKeyLookup` of the task page, WM-08) and a number through the hub's query on the
// workgroups the reader reads; the task found is the one option, Enter or a click opens it. A title - and a key or a
// number that names no task the reader reads, said with the same words for both (invariant 2) - offers the title search
// of the task overview (06-web.md section 5.1a), the one place that searches titles: the header search jumps, the
// overview's search filters its list, and both stay (REVIEW.md, "Use what already exists"). The listbox follows the
// field; the arrow keys move between the options, Escape closes it, the field keeps the focus, and the state of a search
// is said by a polite live region once the typing rests. Below `sm` the header shows the search as an icon button that
// opens the same field in the one dialog (`Sheet`).
//
// **"Create"** opens the one capture form in the dialog (`CreateDialog.tsx`, loaded on first use), preset from where the
// person is (`core/work/capture.ts`).
import { type KeyboardEvent, lazy, Suspense, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { TaskRow } from '../../core/store/slices/tasks';
import { readableWorkgroups } from '../../core/tasks/overview';
import { sendErrorCode } from '../../core/tasks/send';
import { classifySearch, findByNumber, heldByNumber, overviewSearchPath, SEARCH_MAX } from '../../core/work/search';
import { LiveRegion } from '../a11y/LiveRegion';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { ChunkBoundary } from '../lazy/ChunkBoundary';
import { Sheet } from '../responsive/Sheet';
import { useKeyLookup } from '../screens/task/work/useKeyLookup';
import { useOrgView } from '../screens/tasks/hooks';
import { HEADER_ICON_BUTTON, ShellIcon } from '../shell/icons';
import { useAppEnv } from '../shell/context';
import { useWorkNames } from './hooks';
import { taskWords } from '../../core/work/label';
import '../../core/i18n/lazy/worknav';

const CreateDialog = lazy(() => import('./CreateDialog'));

/** How long the typing rests before a number is looked up and a search's state is said. */
export const SEARCH_REST_MS = 250;

/** A number's lookup: the task found (null: none the reader reads), or the failure. */
type Numbered = { readonly number: number } & (
  { readonly status: 'found'; readonly task: string | null } | { readonly status: 'error'; readonly code: string }
);

/** The task with the number `number` (null for no number): the store's row, else the hub's answer. */
function useNumberLookup(org: string, number: number | null): Numbered | null {
  const { app } = useAppEnv();
  const { state, userId } = useOrgView(org);
  const wgs = useMemo(
    () => (state === null || userId === null ? [] : readableWorkgroups(state, userId)),
    [state, userId],
  );
  const [found, setFound] = useState<Numbered | null>(null);
  useEffect(() => {
    if (number === null) return;
    const held = heldByNumber(app.store.getState(), org, number);
    let live = true;
    const timer = setTimeout(() => {
      (held !== null ? Promise.resolve(held.task_id) : findByNumber(app.tasks, wgs, number)).then(
        (task) => live && setFound({ number, status: 'found', task }),
        // a failed read is said as a failure, never as "no task"
        (failure: unknown) => live && setFound({ number, status: 'error', code: sendErrorCode(failure) }),
      );
    }, SEARCH_REST_MS);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [app, org, number, wgs]);
  return number !== null && found?.number === number ? found : null;
}

/** One option of the listbox. */
interface SearchOption {
  readonly id: string;
  readonly label: string;
  readonly go: () => void;
}

/** The search field with its listbox (module comment); `onDone` after it led somewhere (the dialog closes). */
export function SearchBox({
  org,
  onDone,
  autoFocus = false,
}: {
  readonly org: string;
  readonly onDone?: () => void;
  readonly autoFocus?: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const navigate = useNavigate();
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [active, setActive] = useState(0);
  const names = useWorkNames(org);
  const kind = classifySearch(text, names !== null);
  const lookup = useKeyLookup(org, kind.kind === 'key' ? text : '');
  const numbered = useNumberLookup(org, kind.kind === 'number' ? kind.number : null);
  const numberRow = useStore(
    (state): TaskRow | null =>
      numbered?.status === 'found' && numbered.task !== null ? (state.tasks.tasks[numbered.task] ?? null) : null,
    app.store,
  );
  const foundRow: TaskRow | null =
    kind.kind === 'key' && lookup.status === 'found' ? lookup.row : kind.kind === 'number' ? numberRow : null;
  const foundWords = useStore(
    (state) => (foundRow === null ? '' : taskWords(state, foundRow, t('worknav.search.untitled'))),
    app.store,
  );
  const finish = (to: string) => {
    setText('');
    setExpanded(false);
    setActive(0);
    navigate(to);
    onDone?.();
  };
  const searching =
    (kind.kind === 'key' && lookup.status === 'resolving') || (kind.kind === 'number' && numbered === null);
  const missed =
    (kind.kind === 'key' && lookup.status === 'missed') ||
    (kind.kind === 'number' && numbered?.status === 'found' && numbered.task === null);
  const options: SearchOption[] = [];
  if (foundRow !== null) {
    options.push({
      id: `${id}-task`,
      label: t('worknav.search.open', { task: foundWords }),
      go: () => finish(`/o/${encodeURIComponent(foundRow.org_id)}/t/${encodeURIComponent(foundRow.task_id)}`),
    });
  }
  if (kind.kind === 'title' || missed) {
    const typed = text.trim().slice(0, SEARCH_MAX);
    options.push({
      id: `${id}-titles`,
      label: t('worknav.search.titles', { text: typed }),
      go: () => finish(overviewSearchPath(org, typed)),
    });
  }
  const status =
    kind.kind === 'empty'
      ? ''
      : searching
        ? t('worknav.search.searching')
        : kind.kind === 'key' && lookup.status === 'missed'
          ? t(`work.key.${lookup.reason}`, { key: lookup.key })
          : kind.kind === 'number' && numbered?.status === 'error'
            ? t('worknav.search.failed', { reason: error(numbered.code).title })
            : kind.kind === 'number' && missed
              ? t('worknav.search.no-number', { number: kind.number })
              : foundRow !== null && kind.kind === 'key' && lookup.status === 'found' && lookup.former
                ? t('worknav.search.former', { key: lookup.key })
                : t('worknav.search.options', { count: options.length });
  const [said, setSaid] = useState('');
  useEffect(() => {
    if (searching) return;
    const timer = setTimeout(() => setSaid(status), SEARCH_REST_MS);
    return () => clearTimeout(timer);
  }, [status, searching]);
  const shownActive = Math.min(active, Math.max(options.length - 1, 0));
  const open = expanded && kind.kind !== 'empty';
  const onKey = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setExpanded(true);
      if (options.length > 0) {
        const step = event.key === 'ArrowDown' ? 1 : options.length - 1;
        setActive((shownActive + step) % options.length);
      }
    } else if (event.key === 'Enter') {
      event.preventDefault();
      options[shownActive]?.go();
    } else if (event.key === 'Escape' && open) {
      // the listbox closes first; the dialog of a phone closes on the next Escape
      event.preventDefault();
      event.stopPropagation();
      setExpanded(false);
    }
  };
  return (
    <div className="relative min-w-0" data-testid="work.search">
      <label htmlFor={`${id}-field`} className="sr-only">
        {t('worknav.search.label')}
      </label>
      <input
        ref={input}
        id={`${id}-field`}
        type="search"
        role="combobox"
        // only in the dialog of a phone, which opens for the search
        autoFocus={autoFocus}
        className="min-h-11 w-full min-w-0 rounded border border-theme-border-strong bg-theme-surface px-2 text-sm text-theme-text sm:w-48 lg:w-64"
        value={text}
        maxLength={SEARCH_MAX}
        placeholder={t('worknav.search.placeholder')}
        autoComplete="off"
        spellCheck={false}
        aria-expanded={open}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-describedby={`${id}-status`}
        {...(open && options.length > 0 && { 'aria-activedescendant': options[shownActive]!.id })}
        onChange={(event) => {
          setText(event.target.value);
          setExpanded(true);
          setActive(0);
        }}
        onFocus={() => setExpanded(true)}
        onBlur={() => setExpanded(false)}
        onKeyDown={onKey}
        data-testid="work.search.field"
      />
      <div
        className={
          open
            ? 'z-30 mt-1 flex w-full min-w-0 flex-col gap-1 rounded border border-theme-border bg-theme-surface p-2 sm:absolute sm:right-0 sm:w-80'
            : 'hidden'
        }
        data-testid="work.search.popup"
      >
        <ul id={`${id}-list`} role="listbox" aria-label={t('worknav.search.results')} className="flex flex-col gap-1">
          {options.map((option, index) => (
            <li
              key={option.id}
              id={option.id}
              role="option"
              aria-selected={index === shownActive}
              className="flex min-h-11 cursor-pointer items-center rounded px-2 text-sm text-theme-text [overflow-wrap:anywhere] aria-selected:bg-theme-accent-surface aria-selected:text-theme-accent-text"
              // the field keeps the focus: a press on an option does not blur it before the option acts
              onMouseDown={(event) => event.preventDefault()}
              onClick={option.go}
              data-testid="work.search.option"
            >
              {option.label}
            </li>
          ))}
        </ul>
        <p id={`${id}-status`} className="text-xs text-theme-text-muted" data-testid="work.search.status">
          {status}
        </p>
      </div>
      <LiveRegion text={said} testId="work.search.live" />
    </div>
  );
}

/** The header's search below `sm`: an icon button that opens the field in the dialog. */
function SearchButton({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className={`${HEADER_ICON_BUTTON} sm:hidden`}
        aria-label={t('worknav.search.label')}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="work.search.open"
      >
        <ShellIcon id="search" />
      </button>
      {open && (
        <Sheet
          title={t('worknav.search.label')}
          testId="work.search.dialog"
          onClose={() => setOpen(false)}
          dismiss={t('worknav.close')}
        >
          <SearchBox org={org} autoFocus onDone={() => setOpen(false)} />
        </Sheet>
      )}
    </>
  );
}

/** "Create": the prominent button of the header; the dialog with the capture form loads when it opens. */
function CreateButton({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        className="flex min-h-11 min-w-11 shrink-0 items-center justify-center gap-2 rounded bg-blue-700 px-2 text-sm font-semibold text-white hover:opacity-90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-theme-focus sm:px-4"
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        data-testid="work.create"
      >
        <ShellIcon id="plus" className="h-4 w-4" />
        {/* the name of the button at every width; visible from `sm`, below it the icon alone */}
        <span className="max-sm:sr-only">{t('worknav.create')}</span>
      </button>
      {open && (
        <ChunkBoundary
          fallback={
            <Sheet
              title={t('worknav.create.title')}
              testId="work.create.dialog"
              onClose={() => setOpen(false)}
              dismiss={t('worknav.close')}
            >
              <p role="alert">{t('worknav.create.unavailable')}</p>
            </Sheet>
          }
        >
          <Suspense
            fallback={
              <Sheet title={t('worknav.create.title')} testId="work.create.dialog" onClose={() => setOpen(false)}>
                <p role="status" data-testid="work.create.loading">
                  {t('worknav.create.loading')}
                </p>
              </Sheet>
            }
          >
            <CreateDialog org={org} onClose={() => setOpen(false)} />
          </Suspense>
        </ChunkBoundary>
      )}
    </>
  );
}

export default function HeaderWork({ org }: { readonly org: string }) {
  return (
    <div className="flex min-w-0 items-center gap-2" data-testid="work.header">
      <div className="max-sm:hidden">
        <SearchBox org={org} />
      </div>
      <SearchButton org={org} />
      <CreateButton org={org} />
    </div>
  );
}
