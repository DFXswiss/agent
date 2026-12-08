// A detail that is closed until it is asked for (ADR-796: detail collapsed by default): a button with a chevron and
// the summary line (`aria-expanded`, `aria-controls`, a full touch target) and, opened, the detail below it. The
// content is built only while it is open. With `urlKey` the open state lives in the address (`?<key>=1`), so a link
// leads to the opened detail. `inline` is for a row that must stay one line high: the button is one item of the
// caller's wrapping flex row – beside the name, the state and the actions – and the opened detail takes a line of its
// own below them.
import { type ReactNode, useId, useState } from 'react';
import { useQueryParam } from './useQuery';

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
  /** The test id of the block; the button is `<testId>.toggle`, the detail `<testId>.panel`. */
  readonly testId?: string;
}

interface ViewProps extends Pick<DisclosureProps, 'summary' | 'hint' | 'children' | 'inline'> {
  readonly open: boolean;
  readonly onToggle: () => void;
  readonly testId: string;
}

const FOCUS = 'rounded text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

function View({ summary, hint, children, inline = false, open, onToggle, testId }: ViewProps) {
  const panel = useId();
  return (
    <div className={inline ? 'contents' : 'flex min-w-0 flex-col'} data-testid={testId} data-open={String(open)}>
      <button
        type="button"
        className={
          inline
            ? `inline-flex min-h-11 min-w-11 shrink-0 items-center gap-1 text-sm text-gray-700 ${FOCUS}`
            : `flex min-h-11 w-full min-w-0 items-center gap-2 ${FOCUS}`
        }
        aria-expanded={open}
        aria-controls={panel}
        onClick={onToggle}
        data-testid={`${testId}.toggle`}
      >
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
        <span className={inline ? 'underline' : 'min-w-0 break-words font-medium'}>{summary}</span>
        {hint !== undefined && <span className="text-sm text-gray-600">{hint}</span>}
      </button>
      <div
        id={panel}
        hidden={!open}
        className={inline ? 'order-last min-w-0 basis-full pb-2' : 'min-w-0 pb-2 pl-6'}
        data-testid={`${testId}.panel`}
      >
        {open && children}
      </div>
    </div>
  );
}

type Shared = Omit<DisclosureProps, 'urlKey'> & { readonly testId: string };

function Local({ defaultOpen = false, ...view }: Shared) {
  const [open, setOpen] = useState(defaultOpen);
  return <View {...view} open={open} onToggle={() => setOpen(!open)} />;
}

function InAddress({ defaultOpen = false, urlKey, ...view }: Shared & { readonly urlKey: string }) {
  const [value, setValue] = useQueryParam(urlKey);
  const open = value === '1' || (value !== '0' && defaultOpen);
  // the default state leaves the address as it is
  return <View {...view} open={open} onToggle={() => setValue(open === defaultOpen ? (open ? '0' : '1') : null)} />;
}

export function Disclosure({ urlKey, testId = 'calm.disclosure', ...props }: DisclosureProps) {
  return urlKey === undefined ? (
    <Local {...props} testId={testId} />
  ) : (
    <InAddress {...props} testId={testId} urlKey={urlKey} />
  );
}
