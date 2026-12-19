// The account entry of the header (ADR-765; the design's shell): the 44 px account icon "Account and settings", current
// on every page of the category "Account", opens the account menu. The menu is the design's: the person (the initials,
// the own name and below it the short user ID after an "@" in the monospace, as the prototype, then the live connection's ring and word,
// `ConnectionBanner`), then Profile (`/settings`), Settings (`/settings/preferences`),
// AI subscriptions (`/subscriptions`) and the devices of the active organization (`/o/:org/devices`), then Sign out (the
// same sign-out as the account page: push off, then sign out, then the sign-in page). The theme is not in it: it stays
// on Settings, Preferences (ADR-765). It is a keyboard menu: the arrow keys, Home and End move, Escape closes it with
// the focus back on its button, and it closes when the focus leaves it or an entry is chosen.
import { type KeyboardEvent, useEffect, useId, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { SHORT_ID } from '../calm/shortIdLength';
import { useI18n } from '../i18n';
import { signOutHere } from '../push/start';
import { ConnectionBanner, useConnectionNote } from './ConnectionBanner';
import { useAppEnv } from './context';
import { HEADER_ICON_BUTTON, ShellIcon } from './icons';
import { Avatar, usePerson } from './person';

/** Whether `pathname` is a page of the category "Account" (`/settings` and the pages below it). */
export function isAccountPage(pathname: string): boolean {
  return pathname === '/settings' || pathname.startsWith('/settings/');
}

/** An entry of the account menu: 40 px high (44 px below `md`), radius 8, its 16 px icon before the label. */
const ITEM =
  'flex min-h-11 w-full items-center gap-2 rounded px-2 text-left text-sm font-medium text-gray-900 ' +
  'hover:bg-gray-100 focus-visible:bg-gray-100 focus-visible:outline-none md:min-h-10';
const SEPARATOR = 'my-2 border-t border-gray-200';
const KEYS: Readonly<Record<string, (index: number, count: number) => number>> = {
  ArrowDown: (index, count) => (index + 1) % count,
  ArrowUp: (index, count) => (index - 1 + count) % count,
  Home: () => 0,
  End: (_index, count) => count - 1,
};

export function AccountMenu() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const person = usePerson();
  const [open, setOpen] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const noteId = useId();
  const note = useConnectionNote();
  const label = t('shell.settings');
  useEffect(() => {
    if (open) menu.current!.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
  }, [open]);
  const close = () => {
    setOpen(false);
    button.current!.focus();
  };
  const onKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      close();
      return;
    }
    const step = KEYS[event.key];
    if (step === undefined) return;
    event.preventDefault();
    const found = [...menu.current!.querySelectorAll<HTMLElement>('[role="menuitem"]')];
    found[step(found.indexOf(document.activeElement as HTMLElement), found.length)]?.focus();
  };
  const signOut = async () => {
    setLeaving(true);
    setOpen(false);
    await signOutHere(app);
    navigate('/login', { replace: true });
  };
  const shown = person.name === '' ? label : person.name;
  return (
    <div
      ref={root}
      className="relative shrink-0"
      onBlur={(event) => {
        if (!root.current!.contains(event.relatedTarget)) setOpen(false);
      }}
      data-testid="shell.account"
    >
      <button
        ref={button}
        type="button"
        className={HEADER_ICON_BUTTON}
        aria-label={label}
        aria-describedby={note === null ? undefined : noteId}
        title={note === null ? label : `${label} – ${note}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={menuId}
        aria-current={isAccountPage(pathname) ? 'page' : undefined}
        onClick={() => setOpen(!open)}
        onKeyDown={(event) => {
          if (event.key !== 'ArrowDown') return;
          event.preventDefault();
          setOpen(true);
        }}
        data-testid="shell.settings"
      >
        <ShellIcon id="account" />
      </button>
      {note !== null && (
        <span id={noteId} hidden data-testid="shell.account.note">
          {note}
        </span>
      )}
      {open && (
        <div
          ref={menu}
          id={menuId}
          role="menu"
          aria-label={label}
          // the design's account menu: 288 px wide, radius 12, a 1 px line and no shadow, an inset of 8 px
          className="absolute right-0 top-full z-40 mt-2 flex max-h-[calc(100dvh-5rem)] w-72 max-w-[calc(100vw-2rem)] flex-col overflow-y-auto rounded-lg border border-gray-200 bg-white p-2"
          onKeyDown={onKey}
          onMouseDown={(event) => event.preventDefault()}
          // a chosen place closes the menu, also the page that is open already
          onClick={(event) => {
            if ((event.target as HTMLElement).closest('a') !== null) setOpen(false);
          }}
          data-testid="shell.account.menu"
        >
          <div className="flex min-w-0 items-center gap-2 p-2" data-testid="shell.account.person">
            <Avatar name={person.name} testId="shell.account.initials" />
            <span className="grid min-w-0 flex-1">
              <b className="truncate font-semibold text-gray-900">{shown}</b>
              {person.userId !== null && (
                <span className="truncate font-mono text-xs text-gray-500" title={person.userId}>
                  @{person.userId.slice(0, SHORT_ID)}
                </span>
              )}
            </span>
          </div>
          {/* the live connection's ring and word under the person (the design's account menu shows the Live ring) */}
          <div className="flex min-w-0 px-2 pb-2 empty:hidden" data-testid="shell.account.connection">
            <ConnectionBanner />
          </div>
          <div role="separator" className={SEPARATOR} />
          <Link role="menuitem" tabIndex={-1} className={ITEM} to="/settings" data-testid="shell.account.profile">
            <ShellIcon id="account" className="h-4 w-4" />
            {t('shell.account.profile')}
          </Link>
          <Link
            role="menuitem"
            tabIndex={-1}
            className={ITEM}
            to="/settings/preferences"
            data-testid="shell.account.preferences"
          >
            <ShellIcon id="preferences" className="h-4 w-4" />
            {t('shell.account.settings')}
          </Link>
          <Link
            role="menuitem"
            tabIndex={-1}
            className={ITEM}
            to="/subscriptions"
            data-testid="shell.account.subscriptions"
          >
            <ShellIcon id="ai" className="h-4 w-4" />
            {t('shell.category.ai')}
          </Link>
          {person.org !== null && (
            <Link
              role="menuitem"
              tabIndex={-1}
              className={ITEM}
              to={`/o/${encodeURIComponent(person.org)}/devices`}
              data-testid="shell.account.devices"
            >
              <ShellIcon id="devices" className="h-4 w-4" />
              {t('shell.page.devices')}
            </Link>
          )}
          <div role="separator" className={SEPARATOR} />
          <button
            type="button"
            role="menuitem"
            tabIndex={-1}
            className={ITEM}
            aria-disabled={leaving || undefined}
            onClick={() => {
              if (!leaving) void signOut();
            }}
            data-testid="shell.account.signout"
          >
            <ShellIcon id="signout" className="h-4 w-4" />
            {t('shell.account.signout')}
          </button>
        </div>
      )}
    </div>
  );
}
