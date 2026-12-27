// Mentions in a prompt (ADR-906 section 9; work package WM-17), shown only while the hub has work management on.
//
// - **The picker** ("Mention a person"): a search field over a list of the people who read the task's workgroup
//   (`core/work/watchers.ts` `nameable`, from the verified log - nobody else, invariant 2; a support person is no person
//   of the log; the writer is left out). The arrow keys move through the list, Enter inserts `@[<name>](user:<id>)` at
//   the caret of the prompt and gives the prompt the focus after it; Escape closes the picker and gives the focus back
//   to its button. At most `SHOWN` people stand in the list, with the shared picker's note of how many match, its
//   order of the matches and its numbers for people of one name (`lists/choices.ts`).
//   It is not `lists/Picker.tsx` (REVIEW.md "Deviation", named in ADR-906 section 13): that picker is a dialog's list of
//   choices, its search shown only beyond its bound and each row a control of its own; this one completes at the caret
//   of the prompt - a combobox whose search field keeps the focus while the arrow keys move the active option
//   (`aria-activedescendant`) and Enter inserts it.
// - **The notice** below the prompt: whom the hub took as mentioned (`mentioned`: they read the task; whether each is
//   told is their own preference, so the page never says "told") and whom it skipped (they do not read the task), or
//   that naming them failed - the prompt was sent - with "Try again" for the same prompt event, which keeps its place
//   and the focus while it waits.
// - **Earlier failures** (`noticesBefore`, `noticesAfter`): the notice belongs to the last prompt that named people. A
//   failure of an earlier prompt is never dropped: it stands above that notice with its own "Try again" - whether it
//   was shown before the later prompt was sent or arrived only after it (an answer that is no failure shows nothing
//   once a later prompt took the notice). At most `EARLIER` of them stand one by one, in the order of their prompts,
//   each keeping its place while it waits and after its answer; beyond the bound an answered one goes, else the oldest
//   failure moves into one folded line ("{n} earlier mentions could not be named") whose one "Try again" names every
//   folded prompt's people again, each prompt its own request: an answered one leaves the fold, a failed one stays.
//   Only an answered notice is ever dropped. A later prompt that names people clears the answered ones and keeps the
//   failures. The fold has no cap and needs none: it gains at most one entry (a prompt event and at most
//   `MENTION_MAX` people) per prompt the person sent that named people and whose call failed, prompts are sent one at
//   a time by the person, and the notices are kept per task for the signed-in page load (below: until the page is
//   loaded anew or the person signs out) - so what bounds them is the prompts the person sent in this page load, and
//   no failure is lost.
// - **Kept beyond the composer** (`useMentionNotices`): the notices belong to the task, not to one composer - an answer
//   that arrives after the person left the chat or the terminal tab is kept, and the task's next composer (either
//   input) shows it with its "Try again". They are held per signed-in store and start afresh after a sign-out. While
//   the switch is off they stay hidden and nothing of them is sent; once it is on again they stand as they were.
// - **The bound of the hub**: one prompt names at most `MENTION_MAX` (20) people, the most the hub's route takes; a
//   prompt that names more is not sent, and the composer says so calmly with the count, so nobody is cut silently.
// - **The text**: a mention in a prompt reads as `@<name>` (`MentionText.tsx`); while the switch is off the prompt
//   renders exactly as before.
import {
  type KeyboardEvent,
  type RefObject,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react';
import { formatNumber } from '../../../core/i18n';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { byName, mentionText, nameable } from '../../../core/work/watchers';
import { useFocusAfter } from '../../a11y/focusAfter';
import { LiveRegion } from '../../a11y/LiveRegion';
import { useI18n } from '../../i18n';
import { useChoices } from '../../lists/choices';
import { personName } from '../../names/names';
import { useDirectory, useOrgView } from '../../screens/tasks/hooks';
import '../../../core/i18n/lazy/lists';
import '../../../core/i18n/lazy/watching';

/** Naming the people of a prompt to the hub failed. */
export interface FailedMention {
  readonly status: 'failed';
  readonly eventId: string;
  readonly users: readonly string[];
  readonly code: string;
  /** "Try again" waits for the hub: the notice keeps its place and its button. */
  readonly again: boolean;
}

/** What the hub answered the mentions of a prompt. */
export type MentionOutcome =
  | { readonly status: 'naming'; readonly eventId: string; readonly users: readonly string[] }
  | {
      readonly status: 'answered';
      readonly eventId: string;
      readonly users: readonly string[];
      readonly mentioned: readonly string[];
      readonly skipped: readonly string[];
    }
  | FailedMention;

/** The notices of a prompt input: the last prompt's that named people, the earlier ones shown one by one, and the
 *  older failures folded into one line (module comment). */
export interface MentionNotices {
  readonly mentions: MentionOutcome | null;
  /** Oldest prompt first, at most `EARLIER`. */
  readonly earlier: readonly MentionOutcome[];
  /** The failures older than `earlier`, oldest prompt first, each with its prompt event and its people; never
   *  dropped: a failure leaves the fold only by its answer. */
  readonly folded: readonly FailedMention[];
}

export const NO_NOTICES: MentionNotices = { mentions: null, earlier: [], folded: [] };

/** The most notices of earlier prompts shown one by one; older failures stand in one folded line beside them. */
export const EARLIER = 3;

/** The order of the prompts (`order`, the place of each prompt event that named people). */
const byPlace = (order: ReadonlyMap<string, number>) => (a: MentionOutcome, b: MentionOutcome) =>
  order.get(a.eventId)! - order.get(b.eventId)!;

/** At most `EARLIER` notices one by one: beyond the bound an answered one goes, else the oldest failure moves into the
 *  fold - a failure is never dropped. */
function bounded(
  earlier: readonly MentionOutcome[],
  folded: readonly FailedMention[],
  order: ReadonlyMap<string, number>,
): Pick<MentionNotices, 'earlier' | 'folded'> {
  const shown = [...earlier];
  const fold = [...folded];
  while (shown.length > EARLIER) {
    const answered = shown.findIndex((outcome) => outcome.status !== 'failed');
    if (answered >= 0) shown.splice(answered, 1);
    else fold.push(shown.shift() as FailedMention);
  }
  return { earlier: shown, folded: fold.sort(byPlace(order)) };
}

/** A prompt that names people is sent: its notice starts empty; every failure still standing - the last prompt's own,
 *  the earlier ones and the folded ones - stays with its "Try again", the answered ones go. */
export function noticesBefore(was: MentionNotices, order: ReadonlyMap<string, number>): MentionNotices {
  const failed = was.earlier.filter((outcome) => outcome.status === 'failed');
  const own = was.mentions?.status === 'failed' ? [was.mentions] : [];
  return { mentions: null, ...bounded([...failed, ...own], was.folded, order) };
}

/** The hub's `outcome` for a prompt: the last prompt's notice (`last`), the earlier notice of its prompt event, or its
 *  place in the fold (an answer takes it out of the fold, a failure keeps it there); a failure of a prompt whose
 *  notice a later prompt took becomes an earlier one, in the order of the prompts (`order`). */
export function noticesAfter(
  was: MentionNotices,
  outcome: MentionOutcome,
  last: boolean,
  order: ReadonlyMap<string, number>,
): MentionNotices {
  const mentions = last ? outcome : was.mentions;
  const at = was.earlier.findIndex((kept) => kept.eventId === outcome.eventId);
  if (at >= 0) return { ...was, mentions, earlier: was.earlier.map((kept, index) => (index === at ? outcome : kept)) };
  if (was.folded.some((kept) => kept.eventId === outcome.eventId)) {
    const folded = was.folded.flatMap((kept) =>
      kept.eventId !== outcome.eventId ? [kept] : outcome.status === 'failed' ? [outcome] : [],
    );
    return { ...was, mentions, folded };
  }
  if (last || outcome.status !== 'failed') return { ...was, mentions };
  return { mentions, ...bounded([...was.earlier, outcome].sort(byPlace(order)), was.folded, order) };
}

/** The notices of one task's prompt inputs, kept beyond a composer (module comment): the prompt event the last notice
 *  belongs to, the order of the prompts that named people, and who listens. */
export interface HeldNotices {
  readonly generation: number;
  notices: MentionNotices;
  latest: string | null;
  readonly order: Map<string, number>;
  readonly listeners: Set<() => void>;
}

const HELD = new WeakMap<object, Map<string, HeldNotices>>();

/** The notices of `task` in the signed-in `store`; a sign-out (a new `generation`) starts them afresh. */
export function heldNotices(store: { readonly generation: number }, task: string): HeldNotices {
  let tasks = HELD.get(store);
  if (tasks === undefined) {
    tasks = new Map();
    HELD.set(store, tasks);
  }
  const was = tasks.get(task);
  if (was !== undefined && was.generation === store.generation) return was;
  const held: HeldNotices = {
    generation: store.generation,
    notices: NO_NOTICES,
    latest: null,
    order: new Map(),
    listeners: new Set(),
  };
  tasks.set(task, held);
  return held;
}

/** The notices of `task` for a composer: an answer that arrives after the composer went is kept for the next one. */
export function useMentionNotices(store: { readonly generation: number }, task: string) {
  const held = heldNotices(store, task);
  const subscribe = useCallback(
    (listener: () => void) => {
      held.listeners.add(listener);
      return () => {
        held.listeners.delete(listener);
      };
    },
    [held],
  );
  const notices = useSyncExternalStore(subscribe, () => held.notices);
  const update = useCallback((change: (was: MentionNotices) => MentionNotices) => changeNotices(held, change), [held]);
  return { notices, update, held };
}

/** Changes the kept notices and tells every composer of the task. */
function changeNotices(held: HeldNotices, change: (was: MentionNotices) => MentionNotices): void {
  held.notices = change(held.notices);
  for (const listener of [...held.listeners]) listener();
}

/** The last notice belongs to the prompt event `event` (null: to none while a prompt that names people is sent); a
 *  stored prompt also takes its place in the order of the prompts. */
export function heldLatest(held: HeldNotices, event: string | null): void {
  if (event !== null) held.order.set(event, held.order.size);
  held.latest = event;
}

/** The most people the list shows at once (a search narrows it). */
const SHOWN = 8;

type Nameable = ReturnType<typeof byName>[number];
const personKey = (person: Nameable): string => person.user;
const personText = (person: Nameable): string => person.name;

export function MentionPicker({
  task,
  text,
  setText,
  field,
  disabled,
}: {
  readonly task: TaskRow;
  readonly text: string;
  readonly setText: (text: string) => void;
  readonly field: RefObject<HTMLTextAreaElement>;
  readonly disabled: boolean;
}) {
  const { t, locale } = useI18n();
  const { state, userId } = useOrgView(task.org_id);
  const directory = useDirectory(task.org_id, state !== null);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const [active, setActive] = useState(0);
  const [said, setSaid] = useState({ text: '', round: 0 });
  const opener = useRef<HTMLButtonElement>(null);
  // a press of the pointer on the picker's button: its blur leaves the picker open for the click that closes it
  const pressed = useRef(false);
  const input = useRef<HTMLInputElement>(null);
  const caret = useRef(0);
  const id = useId();
  const people = useMemo(
    () => byName(nameable(state, task.wg_id, userId), (user) => personName(t, directory, user)),
    [state, task.wg_id, userId, directory, t],
  );
  const choices = useChoices(people, personKey, personText);
  const matches = useMemo(() => choices.find(search), [choices, search]);
  const found = matches.slice(0, SHOWN);
  useEffect(() => {
    if (open) input.current?.focus();
  }, [open]);
  const current = found[active];

  const focusAfter = useFocusAfter();
  /** Escape: the picker closes and its button takes the focus. */
  const close = () => {
    setOpen(false);
    setSearch('');
    focusAfter(() => opener.current);
  };
  const choose = (person: { user: string; name: string }) => {
    const at = caret.current;
    const mention = mentionText(person.name, person.user);
    const before = text.slice(0, at);
    const spaced = before === '' || /\s$/.test(before) ? mention : ` ${mention}`;
    const after = text.slice(at);
    // one space after the mention: the one the text has there, else a new one
    const gap = /^\s/.test(after) ? '' : ' ';
    setText(`${before}${spaced}${gap}${after}`);
    const end = before.length + spaced.length + 1;
    setSaid((was) => ({ text: t('watching.mention.inserted', { person: person.name }), round: was.round + 1 }));
    setOpen(false);
    setSearch('');
    // once the prompt holds the mention: the prompt takes the focus with the caret after it
    focusAfter(
      () => field.current,
      (element) => (element as HTMLTextAreaElement).setSelectionRange(end, end),
    );
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === 'ArrowDown' && found.length > 0) {
      event.preventDefault();
      setActive((was) => (was + 1) % found.length);
    } else if (event.key === 'ArrowUp' && found.length > 0) {
      event.preventDefault();
      setActive((was) => (was - 1 + found.length) % found.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (current !== undefined) choose(current);
    }
  };
  return (
    <div className="relative" data-testid="chat.mention">
      <button
        ref={opener}
        type="button"
        className="inline-flex min-h-11 items-center rounded-lg border border-theme-border bg-theme-surface px-4 text-sm font-medium text-theme-text md:min-h-8"
        aria-expanded={open}
        aria-controls={open ? `${id}-panel` : undefined}
        disabled={disabled}
        onMouseDown={() => {
          pressed.current = true;
        }}
        onClick={() => {
          pressed.current = false;
          // the button closes an open picker (its blur onto the button left it open for this click)
          if (open) {
            close();
            return;
          }
          // the prompt is mounted beside the button: where its caret stands, the mention goes
          caret.current = field.current!.selectionStart;
          setOpen(true);
        }}
        data-testid="chat.mention.open"
      >
        {t('watching.mention.open')}
      </button>
      {open && (
        <div
          id={`${id}-panel`}
          className="absolute bottom-12 left-0 z-10 flex w-72 max-w-[calc(100vw-2rem)] md:left-auto md:right-0 flex-col gap-2 rounded-lg border border-theme-border bg-theme-surface p-2"
          data-testid="chat.mention.panel"
        >
          <label htmlFor={`${id}-search`} className="sr-only">
            {t('watching.mention.search')}
          </label>
          <input
            id={`${id}-search`}
            ref={input}
            type="search"
            role="combobox"
            aria-expanded
            aria-controls={`${id}-list`}
            aria-activedescendant={current === undefined ? undefined : `${id}-${current.user}`}
            aria-autocomplete="list"
            className="min-h-11 rounded border border-theme-border bg-theme-surface px-2 text-sm text-theme-text md:min-h-8"
            placeholder={t('watching.mention.search')}
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setActive(0);
            }}
            onKeyDown={onKeyDown}
            onBlur={(event) => {
              // a click into the list keeps it open, and so does the press of the pointer on the picker's own button,
              // whose click then closes it; leaving the panel elsewhere - also by Shift+Tab onto that button - closes
              // it without taking the focus away
              const to = event.relatedTarget as Node | null;
              const press = pressed.current && to === opener.current;
              pressed.current = false;
              if (!press && !event.currentTarget.closest('[data-testid="chat.mention.panel"]')?.contains(to)) {
                setOpen(false);
                setSearch('');
              }
            }}
            data-testid="chat.mention.search"
          />
          {found.length === 0 ? (
            <p className="text-sm text-theme-text-muted" data-testid="chat.mention.none">
              {t('watching.mention.none')}
            </p>
          ) : (
            <ul id={`${id}-list`} role="listbox" aria-label={t('watching.mention.list')} className="flex flex-col">
              {found.map((person, index) => (
                <li
                  key={person.user}
                  id={`${id}-${person.user}`}
                  role="option"
                  aria-selected={index === active}
                  tabIndex={-1}
                  className="min-h-11 cursor-pointer rounded px-2 py-2 text-sm text-theme-text aria-selected:bg-theme-accent-surface aria-selected:text-theme-accent-text md:min-h-8"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => choose(person)}
                  data-testid="chat.mention.person"
                  data-user={person.user}
                >
                  {choices.named(person, person.name)}
                </li>
              ))}
            </ul>
          )}
          {matches.length > found.length && (
            // bounded as the shared picker is (`lists/Picker.tsx`, ADR-086 section 1): its note and words
            <p className="text-sm text-theme-text-muted" data-testid="chat.mention.more">
              {t('lists.picker.more', {
                shown: formatNumber(found.length, locale),
                total: formatNumber(matches.length, locale),
              })}
            </p>
          )}
        </div>
      )}
      <LiveRegion text={said.text} round={said.round} testId="chat.mention.live" />
    </div>
  );
}

/** Whom the hub took as mentioned and whom it skipped, or that naming them failed (module comment). */
export function MentionNotice({
  task,
  outcome,
  retry,
}: {
  readonly task: TaskRow;
  readonly outcome: MentionOutcome;
  readonly retry: (failed: FailedMention) => void;
}) {
  const { t, error, locale } = useI18n();
  const { state } = useOrgView(task.org_id);
  const directory = useDirectory(task.org_id, state !== null);
  const list = (users: readonly string[]) =>
    new Intl.ListFormat(locale, { type: 'conjunction' }).format(users.map((user) => personName(t, directory, user)));
  if (outcome.status === 'naming') return null;
  if (outcome.status === 'failed') {
    return (
      <p
        className="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text"
        role="alert"
        data-testid="chat.mention.failed"
        data-code={outcome.code}
      >
        {t('watching.mention.failed', { reason: error(outcome.code).title })}
        <button
          type="button"
          className="min-h-11 rounded border border-theme-border px-2 text-theme-text md:min-h-8"
          aria-disabled={outcome.again || undefined}
          onClick={() => {
            if (!outcome.again) retry(outcome);
          }}
          data-testid="chat.mention.retry"
        >
          {t('watching.mention.retry')}
        </button>
      </p>
    );
  }
  return (
    <p className="text-sm text-theme-text-muted" role="status" data-testid="chat.mention.answered">
      {outcome.mentioned.length > 0 && (
        <span data-testid="chat.mention.mentioned">
          {t('watching.mention.mentioned', { people: list(outcome.mentioned) })}{' '}
        </span>
      )}
      {outcome.skipped.length > 0 && (
        <span data-testid="chat.mention.skipped">
          {t('watching.mention.skipped', { people: list(outcome.skipped) })}
        </span>
      )}
    </p>
  );
}
