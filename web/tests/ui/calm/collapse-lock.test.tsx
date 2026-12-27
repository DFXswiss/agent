// U-WEB-collapse-lock (06-web.md section 12.3c): the collapsible monitoring section of `Disclosure` – closed while
// calm, open by itself on a warning, the person's choice kept over routine updates, and the lock that pins the shown
// state against the chevron, the keyboard and warnings, across navigation and reloads, per user and per section.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { collapseLocksKey, Prefs, type PrefStorage } from '../../../src/core/account/prefs';
import { type CollapseLocks, prefsCollapseLocks } from '../../../src/core/calm/collapse';
import { createI18n } from '../../../src/core/i18n';
import type { Store } from '../../../src/core/store';
import { Disclosure, type DisclosureProps } from '../../../src/ui/calm/Disclosure';
import { AppCollapseLocks, CollapseLocksProvider } from '../../../src/ui/calm/collapse';
import { I18nProvider } from '../../../src/ui/i18n';
import { address, mount } from './harness';

function memory(): PrefStorage & { readonly map: Map<string, string> } {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => void map.set(key, value),
    removeItem: (key) => void map.delete(key),
  };
}

const ID = 'o:org-1:monitoring.capacity';

function Section(props: Partial<DisclosureProps> & { readonly locks: CollapseLocks | null }) {
  const { locks, ...rest } = props;
  const section = (
    <Disclosure summary="Net free over time" lockId={ID} heading={2} testId="sec" {...rest}>
      <p>Chart</p>
    </Disclosure>
  );
  return locks === null ? section : <CollapseLocksProvider value={locks}>{section}</CollapseLocksProvider>;
}

const toggle = () => screen.getByTestId('sec.toggle');
const lock = () => screen.getByTestId('sec.lock');
const isOpen = () => toggle().getAttribute('aria-expanded') === 'true';

describe('a collapsible monitoring section', () => {
  it('is closed while calm and opens by itself on a warning, its heading, aside and lead always in sight', () => {
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(
      <Section locks={locks} aside={<a href="/x">To monitoring</a>} lead={<p role="status">2 low</p>} />,
    );
    expect(screen.getByRole('heading', { level: 2, name: 'Net free over time' })).toContainElement(toggle());
    expect(isOpen()).toBe(false);
    expect(screen.getByTestId('sec.panel')).not.toBeVisible();
    expect(screen.queryByText('Chart')).toBeNull();
    expect(screen.getByRole('link', { name: 'To monitoring' })).toBeVisible();
    expect(screen.getByText('2 low')).toBeVisible();
    expect(screen.getByTestId('sec')).toHaveAttribute('data-attention', 'false');
    view.update(<Section locks={locks} attention />);
    expect(isOpen()).toBe(true);
    expect(screen.getByText('Chart')).toBeVisible();
    expect(screen.getByTestId('sec')).toHaveAttribute('data-attention', 'true');
    // the warning gone, the section closes again (healthy is collapsed)
    view.update(<Section locks={locks} />);
    expect(isOpen()).toBe(false);
  });

  it('shows an aside of the open state on the heading line only while the section is open', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    mount(<Section locks={locks} defaultOpen aside={(open) => open && <button type="button">Range</button>} />);
    expect(isOpen()).toBe(true);
    expect(screen.getByRole('button', { name: 'Range' })).toBeVisible();
    await user.click(toggle());
    expect(isOpen()).toBe(false);
    expect(screen.queryByRole('button', { name: 'Range' })).toBeNull();
  });

  it('keeps the chevron choice over routine updates and opens again on a new warning', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(<Section locks={locks} attention hint="3" />);
    expect(isOpen()).toBe(true);
    await user.click(toggle());
    expect(isOpen()).toBe(false);
    // a routine update of the data: same warning, new figures
    view.update(<Section locks={locks} attention hint="4" />);
    expect(isOpen()).toBe(false);
    // a calm section opened by hand stays open over updates
    view.update(<Section locks={locks} hint="5" />);
    await user.click(toggle());
    expect(isOpen()).toBe(true);
    view.update(<Section locks={locks} hint="6" />);
    expect(isOpen()).toBe(true);
    // the warning comes again: the section opens, also over an earlier "closed"
    await user.click(toggle());
    expect(isOpen()).toBe(false);
    view.update(<Section locks={locks} attention hint="7" />);
    expect(isOpen()).toBe(true);
  });

  it('pins the open state: chevron, Enter and Space do nothing, a calm update keeps it open', async () => {
    const user = userEvent.setup();
    const storage = memory();
    const locks = prefsCollapseLocks(new Prefs(storage), 'user-a');
    const view = mount(<Section locks={locks} attention />);
    expect(lock()).toHaveAttribute('aria-pressed', 'false');
    expect(lock()).toHaveAccessibleName('Lock “Net free over time”');
    await user.click(lock());
    expect(lock()).toHaveAttribute('aria-pressed', 'true');
    expect(lock()).toHaveAttribute('data-pin', 'open');
    expect(screen.getByTestId('sec')).toHaveAttribute('data-locked', 'true');
    expect(screen.getByTestId('sec.lock.status')).toHaveTextContent(/Locked open/);
    expect(JSON.parse(storage.map.get(collapseLocksKey('user-a'))!)).toEqual({ [ID]: 'open' });
    expect(toggle()).toHaveAttribute('aria-disabled', 'true');
    await user.click(toggle());
    expect(isOpen()).toBe(true);
    toggle().focus();
    await user.keyboard('{Enter}');
    await user.keyboard(' ');
    expect(isOpen()).toBe(true);
    // the warning goes: healthy would close it, the pin keeps it open
    view.update(<Section locks={locks} />);
    expect(isOpen()).toBe(true);
  });

  it('pins the closed state against a new warning, and unlocking resumes the automatic opening', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(<Section locks={locks} />);
    await user.click(lock());
    expect(lock()).toHaveAttribute('data-pin', 'closed');
    expect(screen.getByTestId('sec.lock.status')).toHaveTextContent(/Locked closed/);
    view.update(<Section locks={locks} attention />);
    expect(isOpen()).toBe(false);
    await user.click(toggle());
    expect(isOpen()).toBe(false);
    // unlocked with the warning on: it opens by itself
    await user.click(lock());
    expect(lock()).toHaveAttribute('aria-pressed', 'false');
    expect(toggle()).not.toHaveAttribute('aria-disabled');
    expect(screen.getByTestId('sec.lock.status')).toHaveTextContent(/Unlocked/);
    expect(isOpen()).toBe(true);
    expect(locks.pin(ID)).toBeNull();
    // and the chevron works again
    await user.click(toggle());
    expect(isOpen()).toBe(false);
  });

  it('keeps a calm section as it was pinned after unlocking', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    mount(<Section locks={locks} />);
    await user.click(toggle());
    await user.click(lock());
    expect(lock()).toHaveAttribute('data-pin', 'open');
    await user.click(lock());
    expect(isOpen()).toBe(true);
  });

  it('keeps the pin across navigation and a reload, apart for every section and every user', async () => {
    const user = userEvent.setup();
    const storage = memory();
    const first = mount(<Section locks={prefsCollapseLocks(new Prefs(storage), 'user-a')} attention />);
    await user.click(lock());
    first.unmount();
    // a reload: new preferences on the same storage, a calm page now
    const reloaded = prefsCollapseLocks(new Prefs(storage), 'user-a');
    const second = mount(<Section locks={reloaded} />);
    expect(isOpen()).toBe(true);
    expect(lock()).toHaveAttribute('aria-pressed', 'true');
    second.unmount();
    // the same section of another organization is not locked
    mount(<Section locks={reloaded} lockId="o:org-2:monitoring.capacity" />);
    expect(isOpen()).toBe(false);
    expect(lock()).toHaveAttribute('aria-pressed', 'false');
    // nor is the same section of another user of this browser
    const other = prefsCollapseLocks(new Prefs(storage), 'user-b');
    expect(other.pin(ID)).toBeNull();
  });

  it('follows a lock set elsewhere while it is shown (another section of the page, another tab)', () => {
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    mount(<Section locks={locks} attention />);
    act(() => locks.setPin(ID, 'closed'));
    expect(isOpen()).toBe(false);
    expect(lock()).toHaveAttribute('aria-pressed', 'true');
    act(() => locks.setPin(ID, null));
    expect(isOpen()).toBe(true);
  });

  it('is operated by keyboard alone: Tab to the chevron, Tab to the lock, Enter and Space on each', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    mount(<Section locks={locks} aside={<a href="/x">To monitoring</a>} />);
    await user.tab();
    expect(toggle()).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(isOpen()).toBe(true);
    await user.tab();
    expect(lock()).toHaveFocus();
    await user.keyboard(' ');
    expect(lock()).toHaveAttribute('data-pin', 'open');
    await user.tab();
    expect(screen.getByRole('link', { name: 'To monitoring' })).toHaveFocus();
    await user.tab({ shift: true });
    await user.keyboard('{Enter}');
    expect(lock()).toHaveAttribute('aria-pressed', 'false');
  });

  it('keeps the address mode: a pin wins over the address, a click after unlocking writes it again', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    locks.setPin(ID, 'closed');
    mount(<Section locks={locks} urlKey="capacity" />, 'en', '/page?capacity=1');
    expect(isOpen()).toBe(false);
    await user.click(toggle());
    expect(address()).toBe('/page?capacity=1');
    await user.click(lock());
    // calm: unlocking keeps the pinned "closed" as the choice, which is the automatic state - the address drops it
    expect(isOpen()).toBe(false);
    expect(address()).toBe('/page');
    await user.click(toggle());
    expect(address()).toBe('/page?capacity=1');
  });

  it('keeps a calm section opened by hand open when a warning comes and goes', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(<Section locks={locks} />);
    await user.click(toggle());
    expect(isOpen()).toBe(true);
    view.update(<Section locks={locks} attention />);
    expect(isOpen()).toBe(true);
    // the warning clears: nobody closed it, so it stays open
    view.update(<Section locks={locks} />);
    expect(isOpen()).toBe(true);
  });

  it('keeps the address equal to what it shows after a new warning and after unlocking with a warning', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(<Section locks={locks} urlKey="capacity" />, 'en', '/page');
    // opened by hand while calm: kept in the address, and kept over a warning that comes and goes
    await user.click(toggle());
    expect(address()).toBe('/page?capacity=1');
    view.update(<Section locks={locks} urlKey="capacity" attention />);
    expect(isOpen()).toBe(true);
    expect(address()).toBe('/page?capacity=1');
    view.update(<Section locks={locks} urlKey="capacity" />);
    expect(isOpen()).toBe(true);
    // closed by hand with the warning on, then calm, then a new warning: it opens and the "closed" leaves the address
    view.update(<Section locks={locks} urlKey="capacity" attention />);
    await user.click(toggle());
    expect(address()).toBe('/page?capacity=0');
    view.update(<Section locks={locks} urlKey="capacity" />);
    expect(isOpen()).toBe(false);
    view.update(<Section locks={locks} urlKey="capacity" attention />);
    expect(isOpen()).toBe(true);
    await waitFor(() => expect(address()).toBe('/page'));
    expect(isOpen()).toBe(true);
    // locked closed by hand, then unlocked with the warning on: open, and the address holds no "closed"
    await user.click(toggle());
    expect(address()).toBe('/page?capacity=0');
    await user.click(lock());
    expect(lock()).toHaveAttribute('data-pin', 'closed');
    await user.click(lock());
    expect(isOpen()).toBe(true);
    expect(address()).toBe('/page');
  });

  it('clears a closed choice of a section without an address when a new warning comes', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(<Section locks={locks} attention />);
    await user.click(toggle());
    expect(isOpen()).toBe(false);
    view.update(<Section locks={locks} />);
    view.update(<Section locks={locks} attention />);
    expect(isOpen()).toBe(true);
    // the warning clears: the cleared choice leaves the section to the automatic state (calm: closed)
    view.update(<Section locks={locks} />);
    expect(isOpen()).toBe(false);
  });

  it('has a lock beside an inline line as well, in German', async () => {
    const user = userEvent.setup();
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    mount(
      <CollapseLocksProvider value={locks}>
        <div className="flex flex-wrap">
          <Disclosure summary="Abos anzeigen (4)" name="Abos" inline lockId="subscriptions.list" testId="rows">
            <p>Liste</p>
          </Disclosure>
          <a href="/all">Alle</a>
        </div>
      </CollapseLocksProvider>,
      'de',
    );
    const pin = screen.getByTestId('rows.lock');
    expect(pin).toHaveAccessibleName('„Abos“ sperren');
    expect(pin).toHaveAttribute('title', 'Sperren, damit dieser Bereich offen oder zu bleibt, wie er jetzt ist');
    await user.click(pin);
    expect(screen.getByTestId('rows.toggle')).toHaveAttribute('title', expect.stringMatching(/^Zu gesperrt/));
    fireEvent.click(screen.getByTestId('rows.toggle'));
    expect(screen.queryByText('Liste')).toBeNull();
  });

  it('names a section without a text summary plainly, and shows no lock without locks or an ID', () => {
    const locks = prefsCollapseLocks(new Prefs(memory()), 'user-a');
    const view = mount(<Section locks={locks} summary={<span>Chart</span>} />);
    expect(lock()).toHaveAccessibleName('Lock this section');
    view.update(<Section locks={null} />);
    expect(screen.queryByTestId('sec.lock')).toBeNull();
    expect(screen.getByTestId('sec')).not.toHaveAttribute('data-locked');
    view.update(
      <CollapseLocksProvider value={locks}>
        <Disclosure summary="Without an ID" testId="sec">
          <p>Chart</p>
        </Disclosure>
      </CollapseLocksProvider>,
    );
    expect(screen.queryByTestId('sec.lock')).toBeNull();
    // a heading of level 3, without aside
    view.update(<Section locks={locks} heading={3} />);
    expect(within(screen.getByRole('heading', { level: 3 })).getByTestId('sec.toggle')).toBeVisible();
  });

  it('tells a lead that asks whether the section is open', () => {
    const lead = (open: boolean) => <p data-testid="lead">{open ? 'all of them below' : 'the first three'}</p>;
    mount(<Section locks={null} lead={lead} />);
    expect(screen.getByTestId('lead')).toHaveTextContent('the first three');
    fireEvent.click(toggle());
    expect(screen.getByTestId('lead')).toHaveTextContent('all of them below');
  });
});

describe('the locks of the signed-in user', () => {
  /** A store of the app with only what the locks read: the signed-in user. */
  function storeOf(userId: string | null): Store {
    const state = { me: { userId } };
    return { subscribe: () => () => undefined, getState: () => state } as unknown as Store;
  }

  function Frame({
    prefs,
    userId,
    children,
  }: {
    readonly prefs: Prefs;
    readonly userId: string | null;
    readonly children: ReactNode;
  }) {
    return (
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>
          <AppCollapseLocks store={storeOf(userId)} prefs={prefs}>
            {children}
          </AppCollapseLocks>
        </MemoryRouter>
      </I18nProvider>
    );
  }

  it('are kept in the preferences under the user and follow a change of another tab', async () => {
    const user = userEvent.setup();
    const storage = memory();
    const prefs = new Prefs(storage);
    render(
      <Frame prefs={prefs} userId="user-a">
        <Section locks={null} />
      </Frame>,
    );
    await user.click(lock());
    expect(JSON.parse(storage.map.get(collapseLocksKey('user-a'))!)).toEqual({ [ID]: 'closed' });
    // another tab unlocks it: its storage event names the key
    storage.map.delete(collapseLocksKey('user-a'));
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: collapseLocksKey('user-a') }));
    });
    expect(lock()).toHaveAttribute('aria-pressed', 'false');
    // an event of another key changes nothing
    storage.map.set(collapseLocksKey('user-a'), JSON.stringify({ [ID]: 'open' }));
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: 'agent-platform.other' }));
    });
    expect(lock()).toHaveAttribute('aria-pressed', 'false');
    // a cleared storage (key null) is read again
    act(() => {
      window.dispatchEvent(new StorageEvent('storage', { key: null }));
    });
    expect(lock()).toHaveAttribute('aria-pressed', 'true');
  });

  it('are none without a signed-in user', () => {
    render(
      <Frame prefs={new Prefs(memory())} userId={null}>
        <Section locks={null} />
      </Frame>,
    );
    expect(screen.queryByTestId('sec.lock')).toBeNull();
  });
});
