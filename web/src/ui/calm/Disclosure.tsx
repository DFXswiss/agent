// A detail that is closed until it is asked for (ADR-796: detail collapsed by default): a button with a chevron and
// the summary line (`aria-expanded`, `aria-controls`, a full touch target) and, opened, the detail below it. The
// content is built only while it is open. With `urlKey` the open state lives in the address (`?<key>=1`), so a link
// leads to the opened detail. `inline` is for a row that must stay one line high: the button is one item of the
// caller's wrapping flex row – beside the name, the state and the actions – and the opened detail takes a line of its
// own below them. `DisclosureTrigger` is the toggle alone, controlled by its caller, for a row of a windowed list whose
// detail rows are its siblings in the flat list (no panel, no `aria-controls`).
//
// A monitoring section or card (06-web.md section 12.3c, `core/calm/collapse.ts`) is the same block with more:
// - `attention`: an existing warning or error of what it shows (the page's, from the hub's data; no threshold here)
//   opens it by itself; it is closed while calm. The person's own choice stays over routine updates, a new warning
//   opens it again;
// - `lockId`: a lock button beside the chevron (its own button, `aria-pressed`) pins the state shown at that moment,
//   open or closed, in this browser for the signed-in user: while locked, the chevron does nothing (`aria-disabled`,
//   by mouse and keyboard) and a warning changes nothing, across updates, navigation and reloads; unlocking resumes
//   the automatic behaviour. A screen reader hears the change of the lock (a polite status);
// - `heading`: the toggle stands in a heading of that level, so the section keeps its heading in the outline;
//   `aside` stands beside the toggle (links, badges) and `lead` below it (its summary and warnings; a function of the
//   open state where the opened content shows the summary in a place of its own): both are visible
//   whether the section is open or closed. An `aside` that is a function of the open state shows a control of the
//   opened content on the heading's line (the range switch of the charts of the platform overview).
import '../../core/i18n/lazy/calm';
import { type ReactNode, useEffect, useId, useMemo, useState } from 'react';
import { choiceAfterUnlock, choiceOf, type Pin, shownOpen } from '../../core/calm/collapse';
import { useI18n } from '../i18n';
import { useCollapseLocks, usePin } from './collapse';
import { useQueryParam, type WriteMode } from './useQuery';

export interface DisclosureProps {
  /** The line of the button: what the detail is. */
  readonly summary: ReactNode;
  /** A quiet addition to the summary (a count, a state in words). */
  readonly hint?: ReactNode;
  readonly children: ReactNode;
  readonly defaultOpen?: boolean;
  /** Keeps the open state in the address under this key (`1` open, `0` closed, absent: `defaultOpen`). */
  readonly urlKey?: string;
  /** The block lays out nothing itself: its button and its detail are items of the caller's wrapping flex row (the
   *  detail the last one, on a line of its own). */
  readonly inline?: boolean;
  /** The test id of the block; the button is `<testId>.toggle`, the detail `<testId>.panel`, the lock `<testId>.lock`. */
  readonly testId?: string;
  /** An existing warning or error of what the section shows: it opens by itself (module comment). */
  readonly attention?: boolean;
  /** The ID of the section among the user's locks in this browser (with its organization or device where it belongs
   *  to one); with it the section has a lock. */
  readonly lockId?: string;
  /** The name of the section for the lock's label, where `summary` is no text. */
  readonly name?: string;
  /** The toggle stands in a heading of this level. */
  readonly heading?: 2 | 3;
  /** Beside the toggle, visible open or closed (not with `inline`); a function of the open state for a control of the
   *  opened content on the heading's line. */
  readonly aside?: ReactNode | ((open: boolean) => ReactNode);
  /** Below the toggle, visible open or closed: the section's summary and warnings (not with `inline`). */
  readonly lead?: ReactNode | ((open: boolean) => ReactNode);
}

interface ViewProps extends Pick<
  DisclosureProps,
  'summary' | 'hint' | 'children' | 'inline' | 'heading' | 'aside' | 'lead'
> {
  readonly open: boolean;
  readonly onToggle: () => void;
  readonly testId: string;
  readonly attention: boolean;
  /** The lock, when the section has one. */
  readonly lock: LockProps | null;
}

interface LockProps {
  readonly pin: Pin | null;
  readonly name: string;
  readonly onLock: () => void;
  /** What a screen reader hears after the last click on the lock. */
  readonly said: string;
}

const FOCUS = 'rounded text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

function Chevron({ open }: { readonly open: boolean }) {
  return (
    <svg
      viewBox="0 0 20 20"
      className={`h-4 w-4 shrink-0 text-gray-600 motion-safe:transition-transform ${open ? 'rotate-90' : ''}`}
      aria-hidden="true"
      focusable="false"
    >
      <path
        d="M7 4l6 6-6 6"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/**
 * The toggle alone, controlled by its caller, for a row of a windowed list whose detail rows are its siblings in the
 * flat list (the group rows of "Who started whom"): there is no panel, so no `aria-controls`; a closed row renders no
 * detail row it could name. A button of at least 44 px with the summary at the left edge, the quiet hint and the
 * chevron after it; without a summary the chevron alone in a 44 × 44 px button named by `label` (a row whose name
 * stands beside it, as a creator's or a session's row).
 */
export function DisclosureTrigger(
  props: {
    readonly open: boolean;
    readonly onToggle: () => void;
    readonly testId: string;
    /** Further `data-*` attributes of the caller (its own tests). */
    readonly data?: Readonly<Record<`data-${string}`, string>>;
  } & (
    | { readonly summary: ReactNode; readonly hint?: ReactNode; readonly label?: undefined }
    | { readonly label: string; readonly summary?: undefined; readonly hint?: undefined }
  ),
) {
  if (props.label !== undefined)
    return (
      <button
        type="button"
        className={`inline-flex h-11 w-11 shrink-0 items-center justify-center ${FOCUS}`}
        aria-expanded={props.open}
        aria-label={props.label}
        onClick={props.onToggle}
        data-testid={props.testId}
        {...props.data}
      >
        <Chevron open={props.open} />
      </button>
    );
  return (
    <button
      type="button"
      className={`flex min-h-11 w-full min-w-0 items-center gap-2 ${FOCUS}`}
      aria-expanded={props.open}
      onClick={props.onToggle}
      data-testid={props.testId}
      {...props.data}
    >
      <span className="min-w-0 break-words font-medium">{props.summary}</span>
      {props.hint !== undefined && <span className="text-sm text-gray-600">{props.hint}</span>}
      <Chevron open={props.open} />
    </button>
  );
}

/** A padlock, closed while the section is locked. */
function Padlock({ locked }: { readonly locked: boolean }) {
  return (
    <svg viewBox="0 0 20 20" className="h-4 w-4 shrink-0" aria-hidden="true" focusable="false">
      <rect
        x="4"
        y="9"
        width="12"
        height="8"
        rx="1.5"
        fill={locked ? 'currentColor' : 'none'}
        stroke="currentColor"
        strokeWidth="1.8"
      />
      <path
        d={locked ? 'M7 9V6.5a3 3 0 016 0V9' : 'M7 9V6.5a3 3 0 015.6-1.5'}
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
    </svg>
  );
}

/** The lock button of a section: its own control beside the chevron, never inside it. */
function LockButton({ lock, testId }: { readonly lock: LockProps; readonly testId: string }) {
  const { t } = useI18n();
  const { pin } = lock;
  const locked = pin !== null;
  const explain = t(locked ? `calm.lock.pinned-${pin}` : 'calm.lock.free');
  return (
    <>
      <button
        type="button"
        className={`inline-flex min-h-11 min-w-11 shrink-0 items-center justify-center rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ${
          locked ? 'bg-gray-100 text-gray-900' : 'text-gray-600'
        }`}
        aria-pressed={locked}
        aria-label={lock.name === '' ? t('calm.lock.label.plain') : t('calm.lock.label', { name: lock.name })}
        title={explain}
        onClick={lock.onLock}
        data-testid={`${testId}.lock`}
        data-pin={pin ?? 'none'}
      >
        <Padlock locked={locked} />
      </button>
      <span className="sr-only" role="status" data-testid={`${testId}.lock.status`}>
        {lock.said}
      </span>
    </>
  );
}

function View({
  summary,
  hint,
  children,
  inline = false,
  open,
  onToggle,
  testId,
  attention,
  lock,
  heading,
  aside,
  lead,
}: ViewProps) {
  const { t } = useI18n();
  const panel = useId();
  const locked = lock !== null && lock.pin !== null;
  const button = (
    <button
      type="button"
      className={
        // inline: never wider than the caller's row, so a long summary (the preview of a message) breaks into lines
        // inside it instead of letting the page scroll sideways on a phone (ADR-796 C12)
        inline
          ? `inline-flex min-h-11 min-w-11 max-w-full shrink-0 items-center gap-1 text-sm text-gray-700 ${FOCUS}`
          : `flex min-h-11 w-full min-w-0 items-center gap-2 ${FOCUS}`
      }
      aria-expanded={open}
      aria-controls={panel}
      // a locked section keeps its state: the chevron stays focusable and says why it does nothing
      {...(locked && { 'aria-disabled': true, title: t(`calm.lock.pinned-${lock.pin!}`) })}
      onClick={onToggle}
      data-testid={`${testId}.toggle`}
    >
      <Chevron open={open} />
      <span className={inline ? 'min-w-0 underline [overflow-wrap:anywhere]' : 'min-w-0 break-words font-medium'}>
        {summary}
      </span>
      {hint !== undefined && <span className="text-sm text-gray-600">{hint}</span>}
    </button>
  );
  const Heading = heading === undefined ? null : heading === 2 ? 'h2' : 'h3';
  const attributes = {
    'data-testid': testId,
    'data-open': String(open),
    ...(lock !== null && { 'data-locked': String(locked), 'data-attention': String(attention) }),
  };
  const detail = (
    <div
      id={panel}
      hidden={!open}
      className={inline ? 'order-last min-w-0 basis-full pb-2' : 'min-w-0 pb-2 pl-6'}
      data-testid={`${testId}.panel`}
    >
      {open && children}
    </div>
  );
  if (inline)
    return (
      <div className="contents" {...attributes}>
        {button}
        {lock !== null && <LockButton lock={lock} testId={testId} />}
        {detail}
      </div>
    );
  const bare = lock === null && Heading === null && aside === undefined;
  return (
    <div className="flex min-w-0 flex-col" {...attributes}>
      {bare ? (
        button
      ) : (
        <div className="flex min-w-0 flex-wrap items-center gap-x-2">
          {Heading === null ? (
            <div className="min-w-0 flex-1">{button}</div>
          ) : (
            <Heading className={`min-w-0 flex-1 ${heading === 2 ? 'text-lg font-semibold' : 'font-semibold'}`}>
              {button}
            </Heading>
          )}
          {lock !== null && <LockButton lock={lock} testId={testId} />}
          {typeof aside === 'function' ? aside(open) : aside}
        </div>
      )}
      {typeof lead === 'function' ? lead(open) : lead}
      {detail}
    </div>
  );
}

/** The person's own choice of the open state: in the component, or in the address under `urlKey`. */
interface Choice {
  readonly value: boolean | null;
  /** Keeps a choice (null: none); `effect` for a change made from an effect (`WriteMode` of the address). */
  readonly set: (value: boolean | null, mode?: WriteMode) => void;
}

type Shared = Omit<DisclosureProps, 'urlKey'> & { readonly testId: string; readonly choice: Choice };

/** The open state from the pin, the choice and the automatic state (`core/calm/collapse.ts`). */
function Controlled({ defaultOpen = false, attention = false, lockId, name, choice, ...view }: Shared) {
  const { t } = useI18n();
  const locks = useCollapseLocks();
  const pin = usePin(locks, lockId);
  const auto = attention || defaultOpen;
  // a new warning opens the section again over an earlier "closed": that choice is cleared where it is kept (the
  // address too, so a reload or a link shows what the page shows); until the clearing arrives it is set aside while
  // rendering (state derived from a changed input). An "open" choice stays: the warning gone, the section stays open.
  const [seen, setSeen] = useState(attention);
  const [aside, setAside] = useState(false);
  if (seen !== attention) {
    setSeen(attention);
    if (attention && choice.value === false) setAside(true);
  }
  if (aside && choice.value !== false) setAside(false);
  useEffect(() => {
    if (aside && choice.value === false) choice.set(null, 'effect');
  }, [aside, choice]);
  const [said, setSaid] = useState('');
  const current = aside ? null : choice.value;
  const open = shownOpen(pin, current, auto);
  const onToggle = () => {
    // locked: the state stays, by mouse and by keyboard
    if (pin !== null) return;
    setAside(false);
    choice.set(choiceOf(!open, auto));
  };
  const label = name ?? (typeof view.summary === 'string' ? view.summary : '');
  const lock: LockProps | null =
    locks === null || lockId === undefined
      ? null
      : {
          pin,
          name: label,
          said,
          onLock: () => {
            if (pin === null) {
              const next: Pin = open ? 'open' : 'closed';
              locks.setPin(lockId, next);
              setSaid(t(`calm.lock.pinned-${next}`));
              return;
            }
            locks.setPin(lockId, null);
            // with a warning the section follows it again: the kept choice is cleared, also in the address
            const kept = choiceAfterUnlock(pin, attention);
            setAside(false);
            choice.set(kept === null ? null : choiceOf(kept, auto));
            setSaid(t('calm.lock.unlocked'));
          },
        };
  return <View {...view} open={open} onToggle={onToggle} attention={attention} lock={lock} />;
}

function Local(props: Omit<Shared, 'choice'>) {
  const [value, setValue] = useState<boolean | null>(null);
  const choice = useMemo<Choice>(() => ({ value, set: (next) => setValue(next) }), [value]);
  return <Controlled {...props} choice={choice} />;
}

function InAddress({ urlKey, ...props }: Omit<Shared, 'choice'> & { readonly urlKey: string }) {
  const [value, setValue] = useQueryParam(urlKey);
  // the automatic state leaves the address as it is
  const choice = useMemo<Choice>(
    () => ({
      value: value === '1' ? true : value === '0' ? false : null,
      set: (next, mode) => setValue(next === null ? null : next ? '1' : '0', mode),
    }),
    [value, setValue],
  );
  return <Controlled {...props} choice={choice} />;
}

export function Disclosure({ urlKey, testId = 'calm.disclosure', ...props }: DisclosureProps) {
  return urlKey === undefined ? (
    <Local {...props} testId={testId} />
  ) : (
    <InAddress {...props} testId={testId} urlKey={urlKey} />
  );
}
