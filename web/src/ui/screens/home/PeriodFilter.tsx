// The one period of the start page (06-web.md section 4.0, ADR-3861, ADR-4707): one switch of the ranges 1 h, 5 h,
// 24 h, 7 d, 30 d and 90 d for both forms of the page, in the header directly after the organization switcher
// (`PageTools`).
// Every chart and every other figure of the page that depends on a period follows it; none has a switch of its own
// there. The choice is in the address (`?range=`), so a reload and a link keep it; without it, and with one the page
// does not know, the default counts. The ranges of the charts of the subscriptions and of the devices are the same six
// under the same names.
//
// Two forms, picked by the width the header leaves (a container query, so nothing moves after the first paint): the
// segmented control where all six ranges fit side by side in every language (27rem; from 24rem with 8 px instead of
// 12 px at the sides of a range), else one button with the chosen range that opens the same ranges one below the other.
// The header's search gives up width for it first (`PageTools.tsx`). The other form is not displayed, so the keyboard
// and a screen reader meet one.
import { type KeyboardEvent, type RefObject, useCallback, useEffect, useId, useRef, useState } from 'react';
import { DEFAULT_HISTORY_RANGE, HISTORY_RANGES, historyRange } from '../../../core/subscriptions/summary';
import { useQueryParam } from '../../calm/useQuery';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useLeave } from '../../hooks/useLeave';
import { useI18n } from '../../i18n';
import { PageTools } from '../../shell/PageTools';

/** The query parameter of the page's period. */
export const PERIOD_KEY = 'range';

/** The ID of the page's period and its change; the default leaves the address as it is. */
export function usePeriod(): readonly [string, (id: string) => void] {
  const [value, setValue] = useQueryParam(PERIOD_KEY);
  return [historyRange(value).id, (id) => setValue(id === DEFAULT_HISTORY_RANGE ? null : id)];
}

interface Props {
  readonly period: string;
  readonly onPeriod: (id: string) => void;
}

interface MenuProps extends Props {
  readonly root: RefObject<HTMLDivElement>;
  readonly open: boolean;
  readonly setOpen: (open: boolean) => void;
}

/** From `md` the button is 36 px high and takes a press on 44 px (06-web.md section 12.1): its `after:` lies over it and
 *  reaches 4 px above and below it, no wider than the button, so it meets no other control of the bar. The insets count
 *  from inside the button's border of 1 px. */
const HIT_AREA = 'relative md:after:absolute md:after:inset-x-[-1px] md:after:inset-y-[-5px]';

/** The compact form: the chosen range as a button in the look of the organization switcher, and its menu. The arrow
 *  keys choose, as in the segmented control; Enter, Space or a click on a range and Escape close it with the focus back
 *  on the button. A second click on the button closes it, and so does a press or a focus outside of it (`useLeave`).
 *  The button is a disclosure and has no `aria-haspopup`: it opens a radio group, and the attribute knows only a menu,
 *  a list box, a tree, a grid and a dialog, so each value would announce a wrong popup. `aria-expanded` says whether
 *  the ranges are open, and `aria-controls` names them while they exist (ADR-4707 decision 3). */
function PeriodMenu({ period, onPeriod, root, open, setOpen }: MenuProps) {
  const { t } = useI18n();
  const button = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const text = t(`monitoring.range.${period}`);
  useEffect(() => {
    if (open) root.current!.querySelector<HTMLElement>('[role="radio"][tabindex="0"]')!.focus();
  }, [root, open]);
  const leave = useCallback(() => setOpen(false), [setOpen]);
  useLeave(root, leave);
  const close = () => {
    setOpen(false);
    button.current!.focus();
  };
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!open || event.key !== 'Escape') return;
    event.preventDefault();
    close();
  };
  return (
    <div
      ref={root}
      className="relative min-w-0 [@container_(min-width:24rem)]:hidden"
      onKeyDown={onKey}
      data-testid="home.period.compact"
    >
      <button
        ref={button}
        type="button"
        className={`flex h-11 min-w-11 max-w-full items-center justify-center rounded border border-gray-200 bg-theme-ghost-surface px-1 text-sm font-medium text-gray-900 hover:border-gray-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:h-9 [@container_(min-width:6rem)]:px-4 ${HIT_AREA}`}
        aria-label={`${t('monitoring.range.label')}: ${text}`}
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen(!open)}
        data-testid="home.period.open"
      >
        <span className="min-w-0 truncate">{text}</span>
      </button>
      {open && (
        <div
          id={menuId}
          className="absolute left-0 top-full mt-2 rounded-lg border border-gray-200 bg-white p-2"
          // a press inside takes no focus away before its click has chosen the range
          onMouseDown={(event) => event.preventDefault()}
          onClick={(event) => {
            if ((event.target as Element).closest('[role="radio"]') !== null) close();
          }}
          data-testid="home.period.menu"
        >
          <RangeSwitch
            ranges={HISTORY_RANGES}
            value={historyRange(period)}
            onChange={onPeriod}
            testId="home.period.menu"
            layout="flex-col"
          />
        </div>
      )}
    </div>
  );
}

const displayed = (element: Element) => getComputedStyle(element).display !== 'none';

/** Both forms. The styles pick the one that is displayed; when that changes with the width, the menu closes and a focus
 *  in the form that went moves to the other one: to the chosen range, or to the button. */
function PeriodForms({ period, onPeriod }: Props) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const wide = useRef<HTMLDivElement>(null);
  const compact = useRef<HTMLDivElement>(null);
  // the form displayed at the last look, and whether the focus was in the control then
  const wasCompact = useRef(true);
  const focused = useRef(false);
  useEffect(() => {
    wasCompact.current = displayed(compact.current!);
    const observer = new ResizeObserver(() => {
      if (displayed(compact.current!) === wasCompact.current) return;
      wasCompact.current = !wasCompact.current;
      setOpen(false);
      const active = document.activeElement;
      // a browser may already have taken the focus from the element that is no longer displayed
      if (!root.current!.contains(active) && !(focused.current && active === document.body)) return;
      const form = (wasCompact.current ? compact : wide).current!;
      form.querySelector<HTMLElement>('[aria-expanded], [role="radio"][tabindex="0"]')!.focus();
    });
    observer.observe(root.current!);
    return () => observer.disconnect();
  }, []);
  return (
    <div
      ref={root}
      className="flex min-w-0 flex-1 items-center"
      onFocus={() => {
        focused.current = true;
      }}
      onBlur={() => {
        // a focus lost because its form went is still the control's
        if (displayed(compact.current!) === wasCompact.current) focused.current = false;
      }}
      data-testid="home.filters"
    >
      <div ref={wide} className="hidden [@container_(min-width:24rem)]:flex" data-testid="home.period.wide">
        <RangeSwitch
          ranges={HISTORY_RANGES}
          value={historyRange(period)}
          onChange={onPeriod}
          testId="home.period"
          layout="flex-nowrap"
          padding="px-2 [@container_(min-width:27rem)]:px-3"
        />
      </div>
      <PeriodMenu period={period} onPeriod={onPeriod} root={compact} open={open} setOpen={setOpen} />
    </div>
  );
}

export function PeriodFilter(props: Props) {
  return (
    <PageTools>
      <PeriodForms {...props} />
    </PageTools>
  );
}
